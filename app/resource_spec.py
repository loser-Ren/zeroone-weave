# -*- coding: utf-8 -*-
"""画布资源模型（resource spec v1）：基类 + 子类 + 派生模式 + 自定义节点契约。

节点不是「画布上的一个方块」，是**一个资源**。资源分三层说清楚：

  基类 resource      身份 / 位置 / 参数容器 / 运行态 / 产物通道 / 来源
    ├─ media        版本池 + 最终版指针（图片、视频、音频共用）
    │    ├─ image   文生图 / 图片编辑（有参考图即编辑，不落盘）
    │    ├─ video   文生视频 / 图生视频 / 参考生视频 / 对口型
    │    ├─ audio   文本转语音 / 音色克隆
    │    └─ custom  ComfyUI / 外部 API / 插件：界面与调法由声明描述
    ├─ text         提示词手写来源，不触发生成
    └─ output       汇总容器，不生成

两个关键约定，决定了这套东西不会漂：

1. **槽位 vs 字段**：类只声明「有什么槽位」（versions / final / prompt / refs），
   子类声明「槽位从哪个字段读」。存量画布字段名各不相同（images / segments /
   history），映射关系写在 resource_model.json 里，调用方只认槽位。
2. **模式不落盘**：mode 由「输入事实 + 模型能力」现算。存下来的 mode 迟早与
   事实不符（用户删了一条连线却还显示「编辑」），所以每次 resolve 重算。

自定义节点只声明「怎么调」，不带可执行脚本：driver=comfyui/http/plugin，
bind 把参数映射到工作流节点输入或请求体，outputs 把结果映射回槽位。
"""
from __future__ import annotations

import copy
import json
import re
import threading

from . import prompt_refs, workflow_spec, workflow_vars
from pathlib import Path
from typing import Any, Iterable, Optional

FORMAT = "storyboard-resource-model"
VERSION = 1

ROLES = {"identity", "geometry", "param", "input", "output", "state", "provenance", "relation"}
COMPARATORS = {"gte", "lte", "eq", "in", "exists"}
OUTPUT_KINDS = {"image", "video", "audio", "text"}

# 执行方式（driver）注册表：见文件末尾的 _DRIVER_* 三张表。
# 这里只是「合法取值」的集合，真正的校验/绑定/请求体各自在表里有一条 ——
# 加一种执行方式只加表项，不再往 validate_runtime / build_runtime_request 里加 if。

MAX_CLASSES = 32
MAX_MODES = 12
MAX_BINDINGS = 48

# 未在类型声明里写 resource 时，按 type id 兜底映射（存量 node_types.json 也能跑）
DEFAULT_CLASS = {"image": "image", "minimax": "video", "voice": "audio",
                 "prompt": "text", "output": "output"}

_CACHE: dict[str, Any] = {}
_LOCK = threading.RLock()


class ResourceSpecError(ValueError):
    """资源声明不合规。code 供上层翻译成 HTTP 400 的 detail.code。"""

    def __init__(self, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra

    def detail(self) -> dict:
        return {"code": self.code, "message": self.message, **self.extra}


# ---------------------------------------------------------------- 载入与继承

def model_path() -> Path:
    from . import config

    return Path(config.WORKFLOW_DIR) / "_spec" / "resource_model.json"


def _load() -> dict[str, dict]:
    path = model_path()
    try:
        stamp = f"{path}:{path.stat().st_mtime_ns}"
    except OSError as exc:
        raise ResourceSpecError("model_missing", f"资源模型缺失：{path}") from exc
    if _CACHE.get("stamp") != stamp:
        data = json.loads(path.read_text(encoding="utf-8"))
        if str(data.get("format") or "") != FORMAT:
            raise ResourceSpecError("bad_format", f"resource_model.json 的 format 必须是 {FORMAT}")
        rows = data.get("classes") or []
        if not isinstance(rows, list) or not rows or len(rows) > MAX_CLASSES:
            raise ResourceSpecError("bad_class", f"classes 必须是 1~{MAX_CLASSES} 项的数组")
        _CACHE["classes"] = {str(item["id"]): item for item in rows if isinstance(item, dict)}
        _CACHE["stamp"] = stamp
    return _CACHE["classes"]


def classes() -> dict[str, dict]:
    return _load()


def flatten(class_id: str) -> dict:
    """把继承链展开成一份完整声明：槽位合并、模式按「父在前子在后」拼接。

    子类同名槽位覆盖父类（图片类就用这个把 media 的 images 收窄成自己的字段）。
    继承环、未知父类都直接报错 —— 模型文件写错比运行时行为诡异地好查得多。
    """
    rows = classes()
    chain: list[dict] = []
    seen: set[str] = set()
    cur = str(class_id or "")
    while cur:
        if cur in seen:
            raise ResourceSpecError("inherit_cycle", f"资源类继承成环：{' → '.join(seen)}")
        seen.add(cur)
        item = rows.get(cur)
        if item is None:
            raise ResourceSpecError("bad_class", f"未定义的资源类：{cur}")
        chain.append(item)
        cur = str(item.get("inherit") or "")
    out: dict[str, Any] = {"id": class_id, "slots": {}, "modes": [], "conflicts": [],
                           "invariants": [], "produces": [], "consumes": [],
                           "abstract": False, "open": False, "chain": [item["id"] for item in reversed(chain)]}
    contracts: dict[str, Any] = {}
    for item in reversed(chain):
        out["label"] = item.get("label") or out.get("label") or class_id
        out["note"] = item.get("note") or out.get("note") or ""
        out["slots"].update(item.get("slots") or {})
        if isinstance(item.get("tools"), dict):
            # 子类的工具绑定覆盖父类：图片类把 media 的「没绑工具」改成 imageModel
            out.setdefault("tools", {}).update(item["tools"])
        out["modes"] = list(item.get("modes") or []) + out["modes"]
        out["conflicts"] = list(item.get("conflicts") or []) + out["conflicts"]
        out["invariants"] = list(item.get("invariants") or []) + out["invariants"]
        out["produces"] = list(dict.fromkeys(list(item.get("produces") or []) + out["produces"]))
        out["consumes"] = list(dict.fromkeys(list(item.get("consumes") or []) + out["consumes"]))
        out["abstract"] = bool(item.get("abstract", out["abstract"]))
        out["open"] = bool(item.get("open", out["open"]))
        for key in ("ui_contract", "runtime_contract"):
            if item.get(key):
                contracts[key] = item[key]   # 子类在后，覆盖父类（原先用的是最远的父类）
    out.update(contracts)
    # 子类模式在前、父类兜底在后；同 id 只留第一次出现的那个（子类覆盖父类）。
    # 例：text 自己声明了 static，就不该再被基类的 static 顶到后面去。
    seen_modes: set[str] = set()
    modes = []
    for mode in out["modes"]:
        mid = str(mode.get("id") or "")
        if mid and mid in seen_modes:
            continue
        seen_modes.add(mid)
        modes.append(mode)
    out["modes"] = modes
    return out


def catalog() -> dict:
    """类目录：每类都给出展开后的槽位与模式，第三方照着写就是对的。"""
    rows = []
    for cid in classes():
        item = flatten(cid)
        item["modes"] = [mode for mode in item["modes"] if mode.get("id")]
        rows.append(item)
    return {"format": FORMAT, "version": VERSION, "classes": rows,
            "sources": {"model": model_path().as_posix()}}


# ---------------------------------------------------------------- 事实与求值

def _first(payload: dict, keys: Iterable[str]) -> Any:
    for key in keys:
        value = payload.get(key)
        if value not in (None, "", [], {}):
            return value
    return None


def output_of(node: dict, class_id: str = "") -> Any:
    """取一个资源的最终产物：先 final 槽位的字段，再版本池最后一项。

    上游连了线但还没出图时，这里返回空 —— 下游不能把「一根线」当底图，
    与基线 runImage 只看 up.images[0].url 的行为一致。
    """
    try:
        spec = flatten(class_id or class_of(node.get("type") or ""))
    except ResourceSpecError:
        spec = {}
    slots = spec.get("slots") or {}
    for role in ("final", "versions"):
        field = str((slots.get(role) or {}).get("field") or "")
        if not field:
            continue
        value = node.get(field)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, list) and value:
            last = value[-1]
            if isinstance(last, str) and last.strip():
                return last.strip()
            if isinstance(last, dict):
                for key in ("result", "url", "path"):
                    if last.get(key):
                        return last[key]
        if isinstance(value, dict):
            for key in ("result", "url", "path"):
                if value.get(key):
                    return value[key]
    for key in ("finalUrl", "result", "url"):
        if node.get(key):
            return node[key]
    return None


def kind_of(node: dict) -> str:
    """资源产出什么类型（连线 refs 分类靠它）。未知类型按图片处理，与基线一致。"""
    cid = class_of(node.get("type") or "")
    try:
        produces = flatten(cid).get("produces") or []
    except ResourceSpecError:
        produces = []
    for kind in ("image", "video", "audio", "text"):
        if kind in produces:
            return kind
    return "image"


def class_of(type_id: Any, decl: Optional[dict] = None) -> str:
    """节点类型 → 资源类。显式声明优先，其次按 id 兜底，最后 external 退到 custom。"""
    if decl and decl.get("resource"):
        return str(decl["resource"])
    tid = str(type_id or "")
    if tid in DEFAULT_CLASS:
        return DEFAULT_CLASS[tid]
    return "custom"


def _refs_of(node_id: str, connections: Iterable[Any], by_id: dict[str, dict]) -> dict:
    """上游连进来什么。

    `refs.*` 数的是**连线意图**（用户连了就是想要它参与），`ready.*` 数的是
    **已有产物**的条数。分开的理由：连了一个还没出图的节点，模式该显示「编辑 ·
    等底图」，不该当成文生图；但执行前必须知道底图有没有就绪。
    """
    refs = {"images": 0, "videos": 0, "audios": 0, "total": 0, "pending": 0,
            "ready": {"images": 0, "videos": 0, "audios": 0, "total": 0}}
    bucket = {"image": "images", "video": "videos", "audio": "audios"}
    for conn in connections or []:
        if not isinstance(conn, dict) or str(conn.get("to") or "") != node_id:
            continue
        source = by_id.get(str(conn.get("from") or ""))
        if not source:
            continue
        kind = kind_of(source)
        if kind == "text":
            continue  # 文本上游走提示词通道，不算素材引用
        slot = bucket.get(kind, "images")
        refs[slot] += 1
        refs["total"] += 1
        if output_of(source):
            refs["ready"][slot] += 1
            refs["ready"]["total"] += 1
        else:
            refs["pending"] += 1
    return refs


def facts_of(node: dict, connections: Iterable[Any], by_id: dict[str, dict],
             model: Optional[dict] = None, decl: Optional[dict] = None) -> dict:
    """resolve 的输入事实。只放「能看见的事实」，不放猜测。"""
    versions = 0
    spec = flatten(class_of(node.get("type"), decl))
    for slot in (spec.get("slots") or {}).values():
        if slot.get("role") == "output" and slot.get("multiple"):
            value = node.get(str(slot.get("field") or ""))
            if isinstance(value, list):
                versions = max(versions, len(value))
    params = node.get("params") if isinstance(node.get("params"), dict) else {}
    merged = {**params, **{k: v for k, v in node.items() if k not in ("params",)}}
    bound = model_id_of(node)
    return {
        "refs": _refs_of(str(node.get("id") or ""), connections, by_id),
        "own": {"versions": versions},
        # exists 看「节点上有没有填模型标识」，不要求模型目录里查得到：
        # 图片模型列表是前端硬编码的，用目录判断会把生成节点误判成素材位。
        "model": {"exists": bool(bound or model),
                  "id": str((model or {}).get("id") or bound),
                  "modes": list((model or {}).get("modes") or [])},
        "params": merged,
    }


def _get(facts: dict, path: str) -> Any:
    cur: Any = facts
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def _has(value: Any) -> bool:
    """「有这个值吗」。0 / False / 空串 / 空集合都算没有 —— 否则 refs.ready.images=0
    会被判成「已有底图」，编辑模式就带着空底图往下跑了。"""
    if value is None or value is False:
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value != 0
    if isinstance(value, (str, list, dict, tuple)):
        return bool(value)
    return True


def _hit(value: Any, cond: Any) -> bool:
    if not isinstance(cond, dict):
        return value == cond
    if "exists" in cond:
        return bool(cond["exists"]) == _has(value)
    if "in" in cond:
        return value in (cond["in"] or [])
    if "eq" in cond:
        return value == cond["eq"]
    try:
        if "gte" in cond:
            return float(value or 0) >= float(cond["gte"])
        if "lte" in cond:
            return float(value or 0) <= float(cond["lte"])
    except (TypeError, ValueError):
        return False
    return False


def _match(when: Any, facts: dict) -> bool:
    if not isinstance(when, dict):
        return True
    return all(_hit(_get(facts, key), cond) for key, cond in when.items())


def _missing(requires: Iterable[str], facts: dict) -> list[str]:
    out = []
    for key in requires or []:
        if not _hit(_get(facts, key), {"exists": True}):
            out.append(key)
    return out


def resolve(node: dict, connections: Optional[Iterable[Any]] = None,
            by_id: Optional[dict[str, dict]] = None, model: Optional[dict] = None,
            decl: Optional[dict] = None) -> dict:
    """算出一个资源现在的模式与冲突。纯函数：不读盘、不写盘、不改 node。"""
    if not isinstance(node, dict):
        raise ResourceSpecError("bad_node", "节点必须是对象")
    by_id = by_id if by_id is not None else {}
    cid = class_of(node.get("type"), decl)
    spec = flatten(cid)
    facts = facts_of(node, connections or [], by_id, model, decl)
    # 类型自己声明了 modes 就用它（自定义节点常见），否则用资源类的默认模式链
    modes = (decl or {}).get("modes") or spec["modes"]
    chosen, missing = None, []
    for mode in modes:
        if not mode.get("id") or not _match(mode.get("when"), facts):
            continue
        # 第一个 when 命中的就是它，不再降级：缺参数只报缺口，不能偷偷换成别的
        # 模式（用户连了两张图却看到「文生图」比看到「编辑 · 缺底图」更让人困惑）。
        chosen, missing = mode, _missing(mode.get("requires"), facts)
        break
    if chosen is None:
        chosen = {"id": "unknown", "label": "未定义", "produces": []}
    facts["mode"] = chosen["id"]
    conflicts = _conflicts(spec, facts, chosen)
    conflict_codes = {str(item.get("code") or "") for item in conflicts}
    if facts["refs"]["pending"] and "refs_ignored" not in conflict_codes:
        conflicts.append({
            "code": "refs_pending", "level": "warn",
            "message": f"{facts['refs']['pending']} 个上游素材还没出结果，生成前要先等它完成",
        })
    # 工具能力校验走 tool_status 一处：它同时回答「绑的是谁」和「支不支持当前模式」。
    # 老实现这里读 model["modes"]，但目录里根本没有这个字段，等于永远不触发。
    tool = tool_status(node, cid, chosen, model)
    known = {str(item.get("code") or "") for item in conflicts}
    for item in _tool_conflicts(tool):
        if item["code"] not in known:
            conflicts.append(item)
    return {
        "node": str(node.get("id") or ""),
        "type": str(node.get("type") or ""),
        "class": cid,
        "mode": chosen.get("id"),
        "label": chosen.get("label") or chosen.get("id"),
        "produces": list(chosen.get("produces") or spec.get("produces") or []),
        "refs": facts["refs"],
        "versions": facts["own"]["versions"],
        "tool": tool,
        "derived": bool(spec["modes"]) and chosen.get("id") not in (None, "static", "unknown"),
        "missing": missing,
        "conflicts": conflicts,
    }


def _conflicts(spec: dict, facts: dict, chosen: dict) -> list[dict]:
    out = []
    for rule in spec.get("conflicts") or []:
        if not isinstance(rule, dict) or not _match(rule.get("when"), facts):
            continue
        message = str(rule.get("message") or "")
        for key in ("refs.total", "refs.images", "refs.audios"):
            message = message.replace("{" + key + "}", str(_get(facts, key) or 0))
        message = message.replace("{mode_label}", str(chosen.get("label") or ""))
        out.append({"code": str(rule.get("code") or "conflict"),
                    "level": str(rule.get("level") or "warn"), "message": message})
    return out


def model_id_of(node: dict) -> str:
    """节点绑定的模型/工作流标识。各类型字段名不同，这里收成一处。"""
    for key in ("imageModel", "customModel", "workflow", "voiceModel", "model", "tool"):
        value = node.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, dict) and value.get("id"):
            return str(value["id"])
    return ""


# ---------------------------------------------------------------- 工具（调用目标）

MAX_TOOLS = 64


def tool_binding(class_id: str) -> dict:
    """这类节点「调用什么」存在哪个字段、候选从哪来。

    一个节点能跑什么，取决于它绑了哪个工具。绑定声明在资源类里：
    image 绑 imageModel、video 绑 workflow（工作流文件名）、audio 绑 voiceModel。
    """
    try:
        spec = flatten(class_id)
    except ResourceSpecError:
        return {}
    raw = spec.get("tools") or {}
    fields = [str(raw.get("field") or "")] + [str(x) for x in (raw.get("alternate") or [])]
    fields = [item for item in fields if item]
    if not fields:
        return {}
    return {
        "class": class_id,
        "fields": fields,
        "label": str(raw.get("label") or "工具"),
        "catalog": str(raw.get("catalog") or "gen"),
        "kinds": [str(k) for k in (raw.get("kinds") or [])],
        "modes": [str(m) for m in (raw.get("modes") or [])],
    }


def _tool_raw(node: dict, fields: Iterable[str]) -> tuple[str, str]:
    for field in fields:
        value = node.get(field)
        if isinstance(value, dict):
            if value.get("id"):
                return str(value["id"]), field
        elif isinstance(value, str) and value.strip():
            return value.strip(), field
    return "", ""


def lookup_tool(value: Any) -> tuple[Optional[dict], str]:
    """按 id → 别名 → 工作流文件名 三种键找目录条目，返回 (条目, 命中方式)。"""
    wanted = str(value or "").strip()
    if not wanted:
        return None, ""
    try:
        from . import gen_catalog
    except Exception:  # noqa: BLE001  目录坏了不该让整个 resolve 失败
        return None, ""
    row = gen_catalog.model(wanted)
    if row:
        return row, ("id" if row.get("id") == wanted else "alias")
    row = gen_catalog.by_workflow(wanted)
    if row:
        return row, "workflow"
    return None, ""


def _derive_modes(row: dict) -> list[str]:
    """从已有事实推工具能力：endpoint 写着什么、inputs 吃不吃参考图。"""
    if not isinstance(row, dict):
        return []
    endpoint = str(row.get("endpoint") or "").lower()
    for mark, modes in (("text-to-video", ["t2v", "text"]), ("image-to-video", ["i2v", "text"]),
                        ("text-to-image", ["t2i", "text"]), ("image-to-image", ["edit", "i2i"]),
                        ("text-to-speech", ["tts"])):
        if mark in endpoint:
            return modes
    kind = str(row.get("kind") or "")
    inputs = row.get("inputs") if isinstance(row.get("inputs"), dict) else {}
    images = _max_of(inputs.get("images"))
    audios = _max_of(inputs.get("audios"))
    if "video" in kind:
        out = ["t2v", "text"]
        if images >= 1:
            out.append("i2v")
        if images >= 2:
            out.append("ref2v")
        if audios >= 1:
            out.append("lipsync")
        return out
    if "audio" in kind:
        return ["tts", "clone"] if audios >= 1 else ["tts"]
    if kind == "upscale":
        return ["edit"] if images else []
    if kind == "image":
        return ["edit", "i2i"] if images else ["t2i", "text"]
    return []


def _max_of(raw: Any) -> int:
    if not isinstance(raw, dict):
        return 0
    try:
        return int(raw.get("max") or 0)
    except (TypeError, ValueError):
        return 0


def tool_modes(row: Optional[dict]) -> dict:
    """工具能干什么。显式 modes 优先，其次推导 —— 并如实标出是哪来的。

    不只手写 modes：云端条目 endpoint 就写着 text-to-video，本地条目的 inputs
    就写着吃不吃参考图，这些是执行器真正依赖的事实，另抄一份声明只会漂。
    """
    declared = [str(m) for m in (row or {}).get("modes") or [] if str(m)]
    if declared:
        return {"modes": declared, "source": "declared"}
    derived = _derive_modes(row or {})
    return {"modes": derived, "source": "derived" if derived else "unknown"}


def _match_kind(row: dict, raw: str) -> str:
    """条目是靠哪个键被认出来的：id / alias / workflow。"""
    if str(row.get("id") or "") == raw:
        return "id"
    if raw in (row.get("aliases") or []):
        return "alias"
    if str(row.get("workflow") or "").lstrip("/") == str(raw).lstrip("/"):
        return "workflow"
    return "passed"


def tool_status(node: dict, class_id: str, mode: Optional[dict],
                model: Optional[dict] = None) -> dict:
    """节点现在绑的是哪个工具、它能不能干当前这个模式。

    model 传了就直接用它（调用方已经解析过 / 测试注入），不再查目录。
    """
    binding = tool_binding(class_id)
    if not binding:
        return {}
    raw, field = _tool_raw(node, binding["fields"])
    primary = binding["fields"][0]
    out = {"field": field or primary, "label": binding["label"], "binding": raw,
           "id": "", "found": False, "matched_by": "", "name": "",
           "provider": "", "modes": [], "modes_source": "", "billing": "",
           "needs_config": False, "compatible": True, "reason": "", "level": ""}
    if not raw:
        if mode and mode.get("needs_model_modes"):
            out.update({"compatible": False, "level": "warn",
                        "reason": f"未绑定{binding['label']}，将按默认项运行"})
        return out
    if isinstance(model, dict):
        # 调用方已经解析过，这里不重复查目录，但要把「靠什么键认出来的」说清楚
        row, matched = model, _match_kind(model, raw)
    else:
        row, matched = lookup_tool(raw)
    if row is None:
        # 主字段找不到 = 真跑不了；备选字段（customModel 交给插件/AI 应用）只提示
        out.update({"compatible": False, "level": "error" if field == primary else "warn",
                    "reason": f"目录里没有 {raw}"})
        return out
    caps = tool_modes(row)
    out.update({
        "id": str(row.get("id") or raw), "found": True, "matched_by": matched,
        "name": str(row.get("label") or row.get("id") or raw),
        "provider": str(row.get("provider_label") or row.get("provider") or ""),
        "modes": caps["modes"], "modes_source": caps["source"],
        "billing": str(row.get("billing") or ""), "needs_config": bool(row.get("needs_config")),
    })
    need = [str(m) for m in (mode or {}).get("needs_model_modes") or []]
    if caps["modes"] and need and not set(caps["modes"]) & set(need):
        out.update({"compatible": False, "level": "error",
                    "reason": f"该工具不支持「{(mode or {}).get('label') or ''}」"})
    elif out["needs_config"]:
        out.update({"compatible": False, "level": "warn", "reason": "该工具的 key 还没配"})
    # 同一节点挂了两个绑定（workflow + customModel）时如实报出来：
    # 谁生效由执行器定，资源层不替它裁决，但也不能假装另一个不存在。
    out["alternates"] = [{"field": other, "id": value}
                         for other in binding["fields"] if other != field
                         for value in [_tool_raw(node, [other])[0]] if value]
    return out


def _tool_conflicts(tool: dict) -> list[dict]:
    if not tool or tool.get("compatible"):
        return []
    code = ("tool_missing" if not tool.get("binding")
            else "tool_unknown" if not tool.get("found") else "tool_mode_unsupported")
    return [{"code": code, "level": tool.get("level") or "warn",
             "message": str(tool.get("reason") or "")}]


def _image_size_over_cap(row: dict) -> dict:
    """画布清晰度档的超能力提示：真实尺寸 WxH → 是否 over_cap。

    画布只存长边（1024/1536/2048/4096），同一档在不同比例下的真实像素不同，
    超档与否因此要按模型算好整张表，由前端拿 `imgDims()` 的结果查。
    口径与应用页 `/api/gen/models` 的 `params.resolution.options` 同源
    （都是 `gen_resolutions.attach` 的产物），不在画布里另抄一份上限。
    """
    try:
        from . import gen_resolutions, workflow_spec

        probe = copy.deepcopy(row)
        entries = None
        workflow = str(probe.get("workflow") or "")
        if workflow:
            entries = workflow_spec.load(workflow).get("entries") or None
        gen_resolutions.attach(probe, entries)
        options = (((probe.get("params") or {}).get("resolution") or {})
                   .get("options") or [])
        return {str(item.get("value")): True for item in options
                if item.get("over_cap")}
    except Exception:  # noqa: BLE001 —— 提示拿不到就照旧出图，不能挡住工具清单
        return {}


def tools_for(class_id: str, mode: Optional[dict] = None,
              node: Optional[dict] = None) -> dict:
    """某类节点（或某个具体节点）可以挑哪些工具，按「能不能干当前活」排序。"""
    binding = tool_binding(class_id)
    if not binding:
        return {"class": class_id, "field": "", "mode": "", "tools": [], "current": "",
                "note": "这类资源不调用工具"}
    if binding["catalog"] != "gen":
        current = tool_status(node or {}, class_id, mode)
        return {"class": class_id, "field": binding["fields"][0],
                "mode": str((mode or {}).get("id") or ""), "tools": [],
                "current": current.get("binding", ""),
                "note": "工具由 runtime 决定（ComfyUI 工作流 / 外部接口 / 插件页），不查生成目录"}
    rows = _catalog_rows(binding["kinds"])
    need = [str(m) for m in (mode or {}).get("needs_model_modes") or []]
    current = tool_status(node or {}, class_id, mode)
    out = []
    for row in rows:
        caps = tool_modes(row)
        ok = not need or not caps["modes"] or bool(set(caps["modes"]) & set(need))
        out.append({
            "id": str(row.get("id") or ""),
            # 画布节点里存的是短名（imageModel: "krea2"）而不是目录 id，换工具时
            # 前端要把短名写回字段；这里把短名一并给出，前端不用自己拆 id 猜。
            "key": str(next(iter(row.get("aliases") or []), "")
                       or str(row.get("id") or "").split("/")[-1]),
            "name": str(row.get("label") or row.get("id") or ""),
            "provider": str(row.get("provider_label") or row.get("provider") or ""),
            "kind": str(row.get("kind") or ""), "source_kind": str(row.get("source_kind") or ""),
            "billing": str(row.get("billing") or ""), "capability": str(row.get("capability") or ""),
            "workflow": str(row.get("workflow") or ""), "endpoint": str(row.get("endpoint") or ""),
            "modes": caps["modes"], "modes_source": caps["source"],
            "compatible": ok, "reason": "" if ok else "不支持当前模式",
            "needs_config": bool(row.get("needs_config")),
            "needs_source": needs_source(row),
            "steps": int((((row.get("params") or {}).get("steps") or {})
                          .get("default")) or 0),
            # 画布张数能不能直接落到工作流：由契约的 request.params 决定，
            # 前端据此决定「一次 batch=N」还是「循环 N 次 batch=1」。
            "batch_supported": "batch_size" in _request_params(row),
            # 能不能由画布直接跑：只有声明了 request（参数落点）才组装得出请求体。
            # 已接入的云端工作流走 /api/gen/tasks 那条通道，别混进这里的下拉。
            "runnable": bool(_request_params(row)),
            # 基座 / LoRA：能不能挂、以及「这个族配哪些权重」的正则
            "base_lora": bool((row.get("request") or {}).get("base_lora")),
            "base_lora_match": dict((((row.get("request") or {}).get("base_lora") or {})
                                     .get("match") or {})),
            "default": bool(row.get("default")),
            "current": str(row.get("id") or "") == current.get("id"),
            # 4K 等档位是否超出这个模型的声明能力：只给提示，不删档、不夹值
            "size_over_cap": _image_size_over_cap(row) if class_id == "image" else {},
        })
    # 同档时用户自己导入的模型（custom/*）排在内置模板前：内置模板是底座，
    # 用户工作流才是他真正天天用的那一个。只看 id 排序会把 custom/fx-edit
    # 压到 builtin/* 后面，改完模型菜单第一眼就不是自己的工具。
    def _source_rank(row: dict) -> int:
        return 0 if str(row.get("id") or "").startswith(("custom/", "imported/")) else 1

    out.sort(key=lambda r: (not r["compatible"], r["needs_config"], not r["default"],
                            _source_rank(r), r["id"]))
    return {"class": class_id, "field": binding["fields"][0],
            "mode": str((mode or {}).get("id") or ""), "current": current.get("binding", ""),
            "tool": current, "tools": out[:MAX_TOOLS], "total": len(out)}


def _catalog_rows(kinds: Iterable[str]) -> list[dict]:
    try:
        from . import gen_catalog
    except Exception:  # noqa: BLE001
        return []
    wanted = {str(k) for k in kinds}
    rows = gen_catalog.models(include_hidden=True)
    return [row for row in rows if not wanted or str(row.get("kind") or "") in wanted]


def needs_source(row: dict) -> bool:
    """这个工具要不要底图。判据是 request 里有没有 source 落点，不另抄一份声明。"""
    req = (row or {}).get("request")
    return isinstance(req, dict) and isinstance(req.get("params"), dict) \
        and "source" in req["params"]


def _request_params(row: dict) -> dict:
    req = (row or {}).get("request")
    if not isinstance(req, dict) or not isinstance(req.get("params"), dict):
        return {}
    return {str(k): v for k, v in req["params"].items()}


def _optional_param(row: dict, name: str) -> bool:
    """request.params 是「能写什么」，不是「必须给什么」。

    以前两者混着用：模板声明了 negative_prompt 的落点，用户没填负向词就被判
    「缺少参数」，一点生成直接报错 —— 而空负向词本来是最常见的用法。判据：
      · prompt 永远必填（每次生成的正文，缺了必 400）；
      · 声明里有默认值 → 不填就吃默认，不报缺；
      · 文本类参数 → 空串是合法值，不写就保留模板原来的文字。
    素材（底图 / 参考音频）不在此列：没有就是真缺，照旧报。
    """
    if name == "prompt":
        return False
    decl = ((row or {}).get("params") or {}).get(name)
    if not isinstance(decl, dict):
        return False
    if decl.get("default") is not None:
        return True
    return str(decl.get("type") or "").lower() == "text"


def _enum_aligned(entries: dict, row: dict, name: str, value: Any) -> Any:
    """枚举值对齐模板的真实取值：`16:9` → `16:9 (Widescreen)`。

    画布的画幅下拉存的是短值，模板里 ResolutionSelector 的下拉只有带后缀的
    全文，ComfyUI 逐字比对，差一个后缀就 `value not in list` —— 用户点一次
    生成、等一轮才被告知「画面比例填错了」，而错的是我们自己两套写法。
    这里只对齐语义相同的写法（逐字 / 忽略空白与大小写 / 数字比例相同 /
    尺寸逐位相同），归不上就原样返回，让 ComfyUI 自己的报文说话。
    """
    if not isinstance(value, str):
        return value
    # 条目定义在契约里（row.params 只登记目录侧改过的默认值，不一定带 options）
    decl = (entries or {}).get(name)
    if not isinstance(decl, dict):
        decl = ((row or {}).get("params") or {}).get(name)
    if not isinstance(decl, dict):
        return value
    defn = decl.get("def") if isinstance(decl.get("def"), dict) else decl
    if str(defn.get("type") or "").lower() != "enum":
        return value
    options = defn.get("options") or []
    if not options:
        return value
    fixed = workflow_vars.loosen_enum(value, options)
    return value if fixed is None else fixed


def _write(params: dict, at: str, value: Any) -> None:
    """按「节点号.输入名」写一个值；输入名里可以带点（`ref_images.ref_image_0`）。"""
    node_id, _, field = str(at or "").partition(".")
    if not node_id or not field:
        raise ResourceSpecError("bad_request", f"落点不合法：{at!r}")
    bucket = params.get(node_id)
    if not isinstance(bucket, dict):
        bucket = params[node_id] = {}
    bucket[field] = value


def _slot_at(template: str, index: int) -> str:
    return str(template).replace("{i}", str(index))


def _promote_context(refs_spec: dict, files: dict) -> None:
    """接续类模板（段间锚点）的 context 是必填的「接续源视频」，但画布前端只递
    images / videos / audios 三个桶 —— 它不该为每个模板各写一套通道。

    不在这里提升，WF-15 / WF-16 的 `900.file` 永远是 null：LoadVideo 拿不到文件名，
    ComfyUI 直接甩一句执行错误，而画布上看不出「少填了什么」。第 1 条视频当接续源，
    剩下的才进 ref_videos（参考视频），同一条素材不会既当接续源又当参考。
    """
    spec = refs_spec.get("context")
    if not isinstance(spec, dict) or files.get("context"):
        return
    videos = files.get("videos") or []
    if isinstance(videos, str):
        videos = [videos]
    videos = [_ref_name(v)[0] for v in videos if _ref_name(v)[0]]
    if not videos:
        return
    keep = max(1, int(spec.get("max") or 1))
    files["context"] = videos[:keep]
    files["videos"] = videos[keep:]


def _ref_paths(spec: dict) -> list[str]:
    """素材落点清单：`slots` 逐条写明的优先，否则按 `slot` 的 {i} 模板展开。"""
    explicit = spec.get("slots")
    if isinstance(explicit, list) and explicit:
        return [str(item) for item in explicit]
    slot = str(spec.get("slot") or "")
    return [_slot_at(slot, i) for i in range(int(spec.get("max") or 0))]


def _ref_name(item: Any) -> tuple[str, str]:
    """一条参考素材 → (文件名, 显式槽名)。

    窄通道（/api/gen/tasks）认 `{slot, url}` 这种带槽名的条目，画布前端多图补齐
    也按这个格式发；compose 这条路以前直接 `str(item)`，于是 `{'slot': ...}` 被当成
    文件名写进 LoadImage，ComfyUI 只会甩一句「Invalid image file」。两条通道对同一份
    报文必须同一套语义，所以这里统一取文件名并保留槽名。
    """
    if isinstance(item, dict):
        raw = item.get("url") or item.get("path") or item.get("name") or item.get("filename") or ""
        return str(raw), str(item.get("slot") or "").strip()
    if item is None:
        return "", ""
    return str(item), ""


def _place_refs(items: list, paths: list[str], order: list[str]) -> list[tuple[int, str]]:
    """把素材按「显式槽名优先、其余按序补空位」排到落点下标上。

    槽名比顺序可靠：多图编辑的 input_image 在第 1 位、ref_image_2 在第 2 位，
    但画布这条通道解出来的数组顺序不一定跟着契约走（老报文是裸数组）。
    显式槽名认不出来或该槽已占用时退回按序，不因为一条错槽名把整批素材丢掉。
    """
    placed: list[tuple[int, str]] = []
    free = list(range(max(len(paths), 0)))
    for item in items:
        fname, explicit = _ref_name(item)
        if not fname:
            continue
        idx = None
        if explicit and explicit in order:
            idx = order.index(explicit)
            if idx not in free:
                idx = None
        if idx is None:
            idx = free[0] if free else len(placed)
        if idx in free:
            free.remove(idx)
        placed.append((idx, fname))
    return placed


MEDIA_WIDGET_FIELDS = {"image", "audio", "file", "video", "video_file", "mask"}


def _is_media_source(template: Optional[dict], at: str) -> bool:
    """落点是不是「素材源节点」的文件名输入（`LoadImage.image` 这类 widget）。

    LoadImage / LoadAudio / LoadVideo 的 `image` / `audio` / `file` 是**控件值**，
    不接受连线。往这里写 `[节点, 0]` 的话，ComfyUI 会把该输入解析成 None，
    校验报 `'NoneType' object has no attribute 'endswith'`，而它的提示只有
    「没有可交付的文件输出」—— 一句和真因毫无关系的话（2026-11-21 真机踩到）。
    落点本来就是这种源节点时，直接把文件名写进去，不需要另建 loader。

    必须同时看**类名和字段名**：`LoadImages`（复数）的 `ref_image_0` 是 autogrow
    组，那一组槽本来就该接连线 —— 只按 `Load` 前缀判会把它们一起写坏。
    """
    node_id, _, field = str(at or "").partition(".")
    if not node_id or not field or field not in MEDIA_WIDGET_FIELDS:
        return False
    node = (template or {}).get(node_id) or {}
    return str(node.get("class_type") or "").startswith("Load")


def _build_refs(refs_spec: dict, clear: Iterable[str],
                files: dict, keep: Optional[Iterable[str]] = None,
                entries: Optional[dict] = None,
                template: Optional[dict] = None) -> tuple[dict, dict]:
    """把已上传的参考素材铺成「加载节点 + 链接」。

    每份素材一个加载节点（编号从 `loader.id_base` 顺延），视频还要再过一道
    拆帧节点，最后把 `[节点, 0]` 写进第 i 个落点。落点来自 `_ref_paths`：
    同节点连续编号的模板用 `slot` 的 {i} 模板，槽位分散在不同节点的模板
    （qwen 编辑 425/431/447、首尾帧 136.first_frame/last_frame）用 `slots` 逐条写，
    否则第 2 张素材会写回第 1 个槽、最后一张把前面的全盖掉。

    `clear_refs` 里的槽位先全部写成 null —— 模板预置的素材文件名必须被顶掉，
    否则上一次的参考图会和新素材一起进模型。`keep` 是 values 已经写好的落点
    （qwen 编辑的 source 就是第 1 个素材槽），不能被这一轮清空/覆盖。
    """
    params: dict[str, dict] = {}
    protected = {str(item) for item in (keep or []) if item}
    for name in clear or []:
        spec = refs_spec.get(name) or {}
        for at in _ref_paths(spec):
            if at in protected:
                continue
            _write(params, at, None)
    used: dict[str, int] = {}
    _LABEL = {"images": "参考图", "videos": "参考视频", "audios": "参考音频"}
    for name, spec in refs_spec.items():
        names = files.get(name) or []
        if isinstance(names, str):
            names = [names]
        # 声明了上限就必须拦：多出来的不会进模板，静默丢掉比报错更糟——
        # 用户以为 10 张参考都在，实际只用了前 9 张（2026-11-22 体检实测）。
        limit = spec.get("max")
        if isinstance(limit, int) and limit > 0 and len(names) > limit:
            raise ResourceSpecError(
                "too_many_refs",
                f"这个模板最多 {limit} 张{_LABEL.get(name, name)}，现在给了 {len(names)} 张；"
                f"删掉多出来的再提交",
                kind=name, max=limit, got=len(names))
        paths = _ref_paths(spec)
        order = workflow_spec.slot_order(entries or {}, name)
        placed = _place_refs(list(names), paths, order)
        used[name] = len(placed)
        if not placed:
            continue
        if spec.get("direct"):
            # 直接写进模板里已有的节点（接续源视频就属于这种：节点输出已接进引擎）
            for i, fname in placed:
                at = paths[i] if i < len(paths) else _slot_at(str(spec.get("slot") or ""), i)
                if at in protected:
                    continue
                _write(params, at, fname)
            continue
        drive = spec.get("drive") or {}
        # index 允许是 0，不能写 `or -1` —— 0 会被当成没声明，第一条音频就落回 ref 槽了
        raw_index = drive.get("index") if drive else None
        drive_index = int(raw_index) if isinstance(raw_index, int) else -1
        loader = spec.get("loader") or {}
        via = spec.get("via") or None
        for i, fname in placed:
            at = paths[i] if i < len(paths) else _slot_at(str(spec.get("slot") or ""), i)
            if at in protected:
                continue
            if i != drive_index and not via and _is_media_source(template, at):
                # 落点本身就是 LoadImage(431/447)/LoadAudio 这类源节点的文件名控件：
                # 直接写文件名，既不另建 loader，也不能写连线（源节点不收连线）。
                _write(params, at, fname)
                continue
            load_id = str(int(loader.get("id_base") or 9000) + i)
            params[load_id] = {
                "class_type": str(loader.get("class_type") or "LoadImage"),
                "inputs": {str(loader.get("input") or "image"): fname},
                "_meta": {"title": str(loader.get("title") or "").replace("{n}", str(i + 1))},
            }
            src = load_id
            if via:
                via_id = str(int(via.get("id_base") or 0) + i)
                params[via_id] = {
                    "class_type": str(via.get("class_type") or ""),
                    "inputs": {str(via.get("input") or "video"): [load_id, 0]},
                    "_meta": {"title": str(via.get("title") or "").replace("{n}", str(i + 1))},
                }
                src = via_id
            if i == drive_index:
                _write(params, str(drive.get("slot") or ""), [src, 0])
                for at, value in (drive.get("set") or {}).items():
                    _write(params, str(at), value)
            else:
                _write(params, at, [src, 0])
    return params, used


def _apply_base_lora(params: dict, spec: dict, node: dict) -> None:
    """把基座 / LoRA 写进 params：新插一个 LoraLoader，并把采样器的 model 改接过去。

    只改 unet_name 不改采样器的话，LoRA 加了也不生效（采样器还读原 UNET）。
    """
    unet = str(spec.get("unet") or "")
    base = node.get("baseModel")
    if base:
        params[unet] = {"unet_name": base}
    lora = node.get("loraName")
    if not lora:
        return
    strength = float(node.get("loraStrength") or 0.8)
    lora_id = str(spec.get("lora") or "")
    params[lora_id] = {
        "class_type": "LoraLoader",
        "inputs": {"model": [unet, 0], "clip": [str(spec.get("clip") or ""), 0],
                   "lora_name": lora,
                   "strength_model": strength, "strength_clip": strength},
    }
    for sampler in spec.get("samplers") or []:
        sid = str(sampler)
        params[sid] = {**(params.get(sid) if isinstance(params.get(sid), dict) else {}),
                       "model": [lora_id, 0]}


def _size_from_wh(spec: dict, row: dict, entries: dict, values: dict) -> dict:
    """画布递的是宽高、而工具只认「画幅 + 清晰度」时，把宽高换算过去。

    Qwen2.1 Turbo 九步系列（builtin/qwen21-turbo-*）的 request.params 只声明
    `aspect_ratio` / `megapixels`，没有 `width` / `height`；而画布图片节点一直递
    宽高。缺这一层，宽高会被静默丢掉 —— 画幅停在模板原值 9:16，用户选 4:3、
    1K，出来的是 768×1376 的竖图（2026-11-22 现场）。

    只在「模板自己不认宽高、却认画幅（aspect_ratio）」时换算：画幅是唯一能表达
    「用户选了什么形状」的变量。只剩 megapixels 的模板不在此列 —— 它们的输出
    形状跟着底图走，用节点上那个跟素材无关的 aspect 去折算总像素只会改坏画质。
    qwen 多图编辑自 2026-11-24 起在契约里声明了 445.width/height（输出 latent），
    宽高直接写入，不再走这条换算。

    显式给了 aspect_ratio / megapixels 的调用方优先，换算不覆盖。
    """
    if "width" in spec or "height" in spec:
        return values
    if "aspect_ratio" not in spec:
        return values
    try:
        width = int(round(float(values.get("width") or 0)))
        height = int(round(float(values.get("height") or 0)))
    except (TypeError, ValueError):
        return values
    if width <= 0 or height <= 0:
        return values
    from . import gen_resolutions

    derived = gen_resolutions.vars_from_size(entries, row.get("params"), width, height)
    out = dict(values)
    for name, value in derived.items():
        if name in spec and out.get(name) in (None, ""):
            out[name] = value
    return out


def build_request(class_id: str, tool: str, values: Optional[dict] = None,
                  node: Optional[dict] = None, refs: Optional[dict] = None,
                  ref_convert: bool = True) -> dict:
    """把「用户填的值」组装成执行器认的请求体。

    这是工具声明的最后一块：目录说得出这个工具要哪些值、每个值落到工作流哪个
    节点哪个输入，执行器就不用再按模型名写 if/else。以前这些分支写死在
    h3-canvas.js 的 runImage / runVideo / runVoice 里，加一个工具必须改前端 ——
    现在前端只递值（和已上传的参考素材文件名），落点由目录决定。
    """
    binding = tool_binding(class_id)
    if binding and binding.get("catalog") != "gen":
        raise ResourceSpecError("bad_catalog",
                                f"{class_id} 的工具由 runtime 决定，不走生成目录")
    row, matched = lookup_tool(tool)
    if row is None:
        raise ResourceSpecError("tool_unknown", f"目录里没有 {tool}")
    spec = _request_params(row)
    if not spec:
        raise ResourceSpecError("tool_no_request",
                                f"{row.get('id')} 没有声明 request，组装不出调用参数")
    values = dict(values or {})
    node = node if isinstance(node, dict) else {}
    req = row.get("request") or {}
    ref_files = {str(k): v for k, v in (refs or {}).items() if v}
    # 枚举对齐要问契约要 options：读一次，整个 for 复用（每次 load 都是一次文件 IO）
    try:
        entries = workflow_spec.load(str(row.get("workflow") or "")).get("entries") or {}
    except Exception:  # noqa: BLE001 - 契约缺失/损坏按「无枚举」处理，不挡提交
        entries = {}
    values = _size_from_wh(spec, row, entries, values)
    if not values.get("source"):
        # 应用页只递 refs（没有画布那一层 values.source）：编辑类模板的底图就是
        # 第 1 张参考图。不兜这一步，表单提交永远卡在「缺少参数 source」。
        images = ref_files.get("images") or []
        if isinstance(images, str):
            images = [images]
        if images:
            # 带槽名的条目（{slot, url}）要取 url，不能 str()：那会把字典写成文件名。
            # 且要优先取「声明为第 1 个图片槽」的那条 —— 报文顺序不保证跟契约一致
            # （画布老报文是裸数组，补丁层发的是带槽名但顺序照上游连线），拿第 0 条
            # 当底图会出现「主图位和 ref_image_3 是同一张、input_image 那张成了孤儿」。
            head = (workflow_spec.slot_order(entries, "images") or [""])[0]
            chosen = ""
            for item in images:
                fname, slot = _ref_name(item)
                if fname and head and slot == head:
                    chosen = fname
                    break
            if not chosen:
                chosen = _ref_name(images[0])[0]
            if chosen:
                values["source"] = chosen
    params: dict[str, dict] = {}
    filled: dict[str, Any] = {}
    missing: list[str] = []
    for name, item in spec.items():
        if isinstance(item, str):
            at, value = item, values.get(name)
        elif isinstance(item, dict):
            at = str(item.get("at") or "")
            if "const" in item:
                value = item["const"]
            elif item.get("from"):
                # 节点字段优先（画布老数据没有这些字段时留给下面的兜底）
                value = node.get(str(item["from"]))
                # 画布节点上没有这个字段（应用页 / 外部脚本根本没有 node）时必须回落
                # 到入参：`from` 只是「优先读哪里」，不是「只认那里」。以前不回落，
                # 修长边这种带 from 的参数在应用页永远吃默认值（2026-11-22 实测：
                # 选 1024 提交，模板里还是 4096）。
                if value in (None, ""):
                    value = values.get(name)
            else:
                value = values.get(name)
        else:
            continue
        if value in (None, ""):
            # 画布节点上改过的自定义参数存在 node.customParams（参数条只对
            # 「接入模型」下发 /api/gen/tasks，内置模板这条路以前直接丢了）。
            # 这里按契约声明名兜一次：只填声明过的参数，没声明的一个都不塞。
            custom = node.get("customParams")
            if isinstance(custom, dict) and name in custom and custom[name] not in (None, ""):
                value = custom[name]
        if value in (None, "") and isinstance(item, dict) and item.get("default") is not None:
            # 声明里带 default 的参数是「可不填」：没传就吃默认，别报缺少
            value = item["default"]
        if value in (None, ""):
            if not _optional_param(row, name):
                missing.append(name)
            continue
        # libtv 的 {{Mixed N}} 在这里统一改成 H3 的 <Picture N>：所有走画布的
        # 生成入口（图/视频/语音/自定义）都经过本函数，只改一处就全覆盖。
        # prompt_refs 只认白名单标签，{{prompt}} 这类模板占位符不受影响。
        # ref_convert=False 是画布上「H3 转换」开关的关位：用户明确要求原文原样
        # 提交时一个字都不动（外部接口模板、别家 {{...}} 写法都可能需要）。
        if ref_convert and isinstance(value, str):
            value = prompt_refs.normalize(value)
        # 再按目标模型的引用语法收口：Qwen-Image-Edit 系（prompt_ref_style=image）
        # 只认 `<imageN>`，`<Picture N>` 会被当正文编码，参考图指向全失效。
        # 只在条目显式声明时转，其余模板保持 H3 写法。
        style = str(row.get("prompt_ref_style") or "")
        if style and isinstance(value, str) and value:
            value = prompt_refs.to_style(value, style)
        value = _enum_aligned(entries, row, name, value)
        _write(params, at, value)
        filled[name] = value
    ref_files = {str(k): v for k, v in (refs or {}).items() if v}
    _promote_context(req.get("refs") or {}, ref_files)
    # values 已经写好的落点（qwen 编辑的 source = 425.image 就是第 1 个素材槽）：
    # 清槽与铺图都要避开它，否则「清空未提供槽」会把用户的主图也清掉。
    written = {f"{node_id}.{field}" for node_id, body in params.items()
               if isinstance(body, dict) for field in body}
    # 模板要看一眼：落点本身是 LoadImage/LoadAudio 这类源节点时，它的文件名是控件，
    # 不能写连线（写连线 ComfyUI 会把该输入解析成 None）。拿不到模板就按原逻辑走。
    try:
        from . import workflows as _workflows
        template = _workflows.load(str(row.get("workflow") or ""))
    except Exception:  # noqa: BLE001 - 模板不可读时不让组装在这里失败
        template = {}
    ref_params, refs_used = _build_refs(req.get("refs") or {},
                                        req.get("clear_refs") or [], ref_files,
                                        keep=written, entries=entries, template=template)
    for node_id, bucket in ref_params.items():
        current = params.get(node_id)
        if isinstance(current, dict) and node_id in params:
            current.update(bucket)
        else:
            params[node_id] = bucket
    # 本次真正填了哪些契约素材槽：build_workflow 据此把「没填的槽」连同它的加载链
    # 一起摘掉（模板样图不能跟着进模型）。只报名字不给落点，是因为落点的语义属于
    # 契约，摘链的算法属于 workflow_slots，两件事不该混在组装层。
    provided: list[str] = []
    for bucket, count in refs_used.items():
        if count <= 0:
            continue
        provided.extend(workflow_spec.slot_order(entries, bucket)[:count])
    if values.get("source"):
        # 底图走 values.source（不在 refs 里），它占的是契约的第一个图片槽
        first = workflow_spec.slot_order(entries, "images")[:1]
        provided.extend(first)
    for op in req.get("ops") or []:
        if op == "base_lora":
            _apply_base_lora(params, req.get("base_lora") or {}, node)
    workflow = str(row.get("workflow") or "")
    if not workflow:
        raise ResourceSpecError("tool_no_workflow",
                                f"{row.get('id')} 没有工作流，无法在本地执行")
    caps = tool_modes(row)
    # 只写着 null 的节点补丁没有意义（清槽已经在图上做完），留着只会让
    # 「没传底图」这类请求看起来像改过节点 —— 也挡住 return 里的干净报文。
    params = {node_id: values for node_id, values in params.items()
              if not (values and all(item is None for item in values.values()))}
    body = {"workflow_json": workflow,
            "type": str((row.get("request") or {}).get("type") or row.get("id")),
            "params": params}
    uniq_provided = list(dict.fromkeys(name for name in provided if name))
    if uniq_provided:
        body["provided_slots"] = uniq_provided
    return {
        "tool": {"id": str(row.get("id") or ""), "name": str(row.get("label") or ""),
                 "short": str(row.get("short") or ""),
                 "matched_by": matched, "modes": caps["modes"],
                 "modes_source": caps["source"], "needs_source": needs_source(row),
                 "ops": [str(x) for x in (row.get("request") or {}).get("ops") or []],
                 "base_lora": bool(req.get("base_lora"))},
        "body": body,
        "filled": filled, "missing": missing, "refs_used": refs_used,
    }


# ---------------------------------------------------------------- 自定义节点执行

BIND_REF_RE = re.compile(r"^refs\.([a-z_]+)\[(\d+)\]$")


def _bind_value(key: str, node: dict, refs: dict) -> Any:
    """bind 左边取什么值。

    参数取 `node.params.X`，老节点把参数直接写在顶层就退到 `node.X`；
    参考素材取 `refs.images[0]` 这种带下标的写法，或整个列表 `refs.images`。
    """
    if key.startswith("params."):
        name = key[len("params."):]
        params = node.get("params") if isinstance(node.get("params"), dict) else {}
        return params[name] if name in params else node.get(name)
    if not key.startswith("refs."):
        return None
    hit = BIND_REF_RE.match(key)
    if hit:
        seq = refs.get(hit.group(1)) or []
        index = int(hit.group(2))
        return seq[index] if 0 <= index < len(seq) else None
    return refs.get(key[len("refs."):])


def build_runtime_request(decl: dict, node: Optional[dict] = None,
                          refs: Optional[dict] = None,
                          ref_convert: bool = True) -> dict:
    """自定义节点：按 runtime 声明把参数与参考素材组装成一次调用。

    这是「自定义节点也能跑」的最后一段：界面（ui）由声明描述，调法（runtime）
    也由声明描述，执行器不认识任何具体节点号。
      driver=comfyui → 回 canvas-comfy-tasks 的请求体
      driver=http    → 回 url + json（外部接口）
      driver=plugin  → 只回 handler，由插件宿主页执行（服务端不替它跑代码）
    缺值如实进 missing，不静默丢参数 —— 自定义节点最容易出的问题就是「少填一项，
    跑出来是默认值」，那比报错难查得多。
    """
    node = node if isinstance(node, dict) else {}
    refs = refs if isinstance(refs, dict) else {}
    rt = (decl or {}).get("runtime")
    if not isinstance(rt, dict) or not rt.get("driver"):
        raise ResourceSpecError("no_runtime",
                                f"{(decl or {}).get('id') or '该类型'} 没有 runtime 声明，无从执行")
    driver = str(rt["driver"])
    apply_bind = DRIVER_BIND_APPLY.get(driver)
    if apply_bind is None:
        raise ResourceSpecError("bad_runtime", f"不认识的执行方式：{driver}")
    bind = rt.get("bind") if isinstance(rt.get("bind"), dict) else {}
    params: dict[str, Any] = {}
    filled: dict[str, Any] = {}
    missing: list[str] = []
    for key, target in bind.items():
        if not isinstance(target, dict):
            continue
        value = _bind_value(str(key), node, refs)
        if value in (None, "", []):
            # 工具包的可选参数（字幕/排序等）留空是合法的：标了 optional 就不进 missing，
            # 端点拿到空串自己用默认值。没标的仍如实报缺，避免静默跑默认值。
            if target.get("optional"):
                value = ""
            else:
                # 报给人看的名字：bind 键是内部写法（refs.videos[0]），直接抛给用户
                # 等于让他去读声明。声明里写了 label 就用 label。
                missing.append(str(target.get("label") or key))
                continue
        # 自定义节点同一口径：开关开着才把 {{Mixed N}} 写成 <Picture N>
        if ref_convert and isinstance(value, str):
            value = prompt_refs.normalize(value)
        apply_bind(params, str(key), target, value)
        filled[str(key)] = value
    type_id = str((decl or {}).get("id") or "")
    out = {"driver": driver, "type_id": type_id, "outputs": rt.get("outputs") or [],
           "filled": filled, "missing": missing,
           "body": DRIVER_BODIES[driver](rt, type_id, params)}
    return out


def resolve_canvas(nodes: Iterable[Any], connections: Optional[Iterable[Any]] = None,
                   models: Optional[dict[str, dict]] = None) -> dict:
    """整张画布一次算完：前端角标、生成前体检都用它。"""
    rows = [item for item in (nodes or []) if isinstance(item, dict)]
    by_id = {str(item.get("id") or ""): item for item in rows}
    models = models or {}
    try:  # 类型自带 modes 时要看类型声明；拿不到就只按资源类算
        from . import node_spec

        decls = node_spec.types()
    except Exception:  # noqa: BLE001
        decls = {}
    out, problems = {}, []
    memo: dict[str, tuple] = {}
    for node in rows:
        try:
            decl = decls.get(str(node.get("type") or ""))
            raw = model_id_of(node)
            # 传了 models 就以它为准（测试注入 / 调用方已解析），否则按 id·别名·工作流名查目录
            if raw and raw not in models and raw not in memo:
                memo[raw] = lookup_tool(raw)
            model = models[raw] if raw in models else (memo[raw][0] if raw else None)
            res = resolve(node, connections, by_id, model, decl)
        except ResourceSpecError as exc:
            problems.append({"node": str(node.get("id") or ""), "reason": exc.message})
            continue
        out[res["node"]] = res
    errors = [row for row in out.values() if any(c.get("level") == "error" for c in row["conflicts"])]
    return {"resources": out, "problems": problems,
            "summary": {"total": len(out), "errors": len(errors),
                        "with_conflicts": len([r for r in out.values() if r["conflicts"]])}}


# ---------------------------------------------------------------- 自定义节点校验

# ---------------------------------------------------------------- 执行方式注册表
#
# 一种 driver 三件事：声明怎么校验、bind 落到请求体的哪里、最终请求体长什么样。
# 以前这三件事各自散在 validate_runtime / build_runtime_request 的 if 分支里，
# 加一种执行方式要改四五处（还有两处在前端），漏一处就是「装上了但跑不起来」。
# 现在加一种方式：这张表各加一条 + 前端 canvas-custom-node.js 的 RUNNERS 加一行。

# bind 的每一项必须带哪些键（缺了就没法落到请求上）
DRIVER_BIND_REQUIRES = {"comfyui": ("node", "input"), "http": ("body",), "plugin": ()}


def _bind_comfy(params: dict, key: str, target: dict, value: Any) -> None:
    node_id = str(target.get("node") or "")
    input_name = str(target.get("input") or "")
    if not node_id or not input_name:
        raise ResourceSpecError("bad_bind", f"{key} 缺 node 或 input")
    params.setdefault(node_id, {})[input_name] = value


def _bind_body(params: dict, key: str, target: dict, value: Any) -> None:
    body_key = str(target.get("body") or "")
    if not body_key:
        raise ResourceSpecError("bad_bind", f"{key} 缺 body 字段名")
    params[body_key] = value


DRIVER_BIND_APPLY = {"comfyui": _bind_comfy, "http": _bind_body, "plugin": _bind_body}


def _body_comfyui(rt: dict, type_id: str, params: dict) -> dict:
    return {"workflow_json": str(rt.get("workflow") or ""),
            "type": type_id.replace(".", "-") or "custom",
            "params": params}


def _body_http(rt: dict, type_id: str, params: dict) -> dict:
    return {"url": str(rt.get("endpoint") or ""),
            "method": str(rt.get("method") or "POST"), "json": params}


def _body_plugin(rt: dict, type_id: str, params: dict) -> dict:
    return {"handler": str(rt.get("handler") or "")}


DRIVER_BODIES = {"comfyui": _body_comfyui, "http": _body_http, "plugin": _body_plugin}


def _check_comfyui(raw: dict, out: dict) -> None:
    workflow = str(raw.get("workflow") or "").strip()
    if not workflow:
        raise ResourceSpecError("bad_runtime", "comfyui 驱动必须给 workflow 路径")
    out["workflow"] = workflow[:200]


def _check_http(raw: dict, out: dict) -> None:
    endpoint = str(raw.get("endpoint") or "").strip()
    # 完整 URL 或以 / 开头的同源路径都收：工具包写 /api/... 就不绑死端口，
    # 前端 fetch 相对路径天然落在当前站点（自定义节点 driver=http 的执行口）。
    if not endpoint.startswith(("http://", "https://", "/")):
        raise ResourceSpecError("bad_runtime",
                                "http 驱动的 endpoint 必须是 http(s) 地址或以 / 开头的路径")
    out["endpoint"] = endpoint[:300]
    out["method"] = "POST"
    # after=task：接口只回一个任务号，产物得等任务跑完再取（插帧这类 GPU 活儿
    # 不能同步阻塞在 HTTP 里）。值域收窄成「空 / task」——写别的等于让节点
    # 拿到 task_id 却当成产物，最后报「成功但没有产物」，不如声明时就拦下。
    after = str(raw.get("after") or "").strip().lower()
    if after and after != "task":
        raise ResourceSpecError("bad_runtime", "runtime.after 只能留空或写 task")
    out["after"] = after


def _check_plugin(raw: dict, out: dict) -> None:
    if not str(raw.get("handler") or "").strip():
        raise ResourceSpecError("bad_runtime", "plugin 驱动必须给 handler")
    out["handler"] = str(raw["handler"])[:120]


DRIVER_CHECKS = {"comfyui": _check_comfyui, "http": _check_http, "plugin": _check_plugin}
DRIVERS = set(DRIVER_CHECKS)          # 合法取值集合（目录/校验/文档共用这一份）


def validate_runtime(raw: Any) -> dict:
    """校验自定义节点的调用声明。只认契约，不解析、不执行工作流内容。"""
    if not isinstance(raw, dict):
        raise ResourceSpecError("bad_runtime", "runtime 必须是对象")
    driver = str(raw.get("driver") or "").strip().lower()
    check = DRIVER_CHECKS.get(driver)
    if check is None:
        raise ResourceSpecError("bad_runtime", f"runtime.driver 只能是 {'/'.join(sorted(DRIVERS))}")
    bind = raw.get("bind") or {}
    if not isinstance(bind, dict) or len(bind) > MAX_BINDINGS:
        raise ResourceSpecError("bad_bind", f"runtime.bind 必须是对象，最多 {MAX_BINDINGS} 条")
    requires = DRIVER_BIND_REQUIRES.get(driver, ())
    for key, target in bind.items():
        if not isinstance(target, dict):
            raise ResourceSpecError("bad_bind", f"bind[{key}] 必须是对象")
        if not str(key).startswith(("params.", "refs.")):
            raise ResourceSpecError("bad_bind", f"bind 的键 {key} 必须以 params. 或 refs. 开头")
        for name in requires:
            if not target.get(name):
                raise ResourceSpecError("bad_bind", f"bind[{key}] 缺 {name}")
    outputs = raw.get("outputs") or []
    if not isinstance(outputs, list) or not outputs:
        raise ResourceSpecError("bad_outputs", "runtime.outputs 至少要声明一项")
    for item in outputs:
        if not isinstance(item, dict) or str(item.get("kind") or "") not in (
                "image", "video", "audio", "text"):
            raise ResourceSpecError("bad_outputs", "runtime.outputs 的 kind 只能是 image/video/audio/text")
    out = {"driver": driver, "bind": {str(k): dict(v) for k, v in bind.items()},
           "outputs": [{"kind": str(item["kind"]),
                        "slot": str(item.get("slot") or "versions"),
                        **{k: str(v) for k, v in item.items() if k in ("node", "json", "url")}}
                       for item in outputs]}
    check(raw, out)
    return out


def validate_modes(raw: Any) -> list[dict]:
    """节点类型自己声明的模式（可选）。写法与类里的 modes 完全一致。

    自定义节点最常需要这个：一个 ComfyUI 节点往往既能文生图、也能吃参考图编辑，
    它自己的模式比「类默认的 invoke」更准确。
    """
    if raw is None:
        return []
    if not isinstance(raw, list) or not raw or len(raw) > MAX_MODES:
        raise ResourceSpecError("bad_modes", f"modes 必须是 1~{MAX_MODES} 项的数组")
    out = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ResourceSpecError("bad_modes", f"modes[{index}] 必须是对象")
        mid = str(item.get("id") or "").strip()
        if not mid or not mid.replace("-", "").replace("_", "").isalnum():
            raise ResourceSpecError("bad_modes", f"modes[{index}] 的 id 只能用小写字母/数字/-/_")
        when = item.get("when")
        if when is not None and not isinstance(when, dict):
            raise ResourceSpecError("bad_modes", f"模式 {mid} 的 when 必须是对象")
        for key, cond in (when or {}).items():
            if isinstance(cond, dict) and not set(cond) <= COMPARATORS:
                raise ResourceSpecError("bad_modes",
                                        f"模式 {mid} 的 when.{key} 只支持 {'/'.join(sorted(COMPARATORS))}")
        requires = item.get("requires") or []
        if not isinstance(requires, list):
            raise ResourceSpecError("bad_modes", f"模式 {mid} 的 requires 必须是数组")
        row = {"id": mid, "label": str(item.get("label") or mid)[:24],
               "when": dict(when or {}),
               "requires": [str(key)[:40] for key in requires],
               "produces": [str(k) for k in (item.get("produces") or []) if str(k) in OUTPUT_KINDS],
               "needs_model_modes": [str(k)[:24] for k in (item.get("needs_model_modes") or [])]}
        if item.get("hint"):
            row["hint"] = str(item["hint"])[:120]
        out.append(row)
    if out[-1].get("when"):
        raise ResourceSpecError("bad_modes", "最后一个模式必须是无条件兜底（when 为空对象）")
    return out


def validate_ui(raw: Any) -> dict:
    """自定义节点的界面声明：只有分组与字段顺序，不允许自带 HTML/JS。

    分组键收 `sections` 与 `groups` 两种写法：早期工具包的声明里写的是 `groups`
    （见 data/canvas-node-types/local.video-compose.json），只认 `sections` 会让
    那份声明的分组被静默丢掉 —— 界面上六个参数一个都不显示，而校验不报错。
    两种都写时以 `sections` 为准，由 node_spec.lint() 提示重复。
    """
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ResourceSpecError("bad_ui", "ui 必须是对象")
    frame = str(raw.get("frame") or "").strip()
    if frame and not frame.startswith("plugin://"):
        raise ResourceSpecError("bad_ui", "ui.frame 只允许 plugin://<appid>/<page>（走插件宿主）")
    sections = raw.get("sections")
    if sections is None:
        sections = raw.get("groups")
    sections = sections or []
    if not isinstance(sections, list) or len(sections) > 8:
        raise ResourceSpecError("bad_ui", "ui.sections（或 ui.groups）必须是数组，最多 8 组")
    out = {"sections": []}
    for item in sections:
        if not isinstance(item, dict):
            raise ResourceSpecError("bad_ui", "每个 section 必须是对象")
        fields = item.get("fields") or []
        if not isinstance(fields, list) or len(fields) > 16:
            raise ResourceSpecError("bad_ui", "section.fields 必须是数组，最多 16 项")
        # 组名的两种写法：早期工具包写 label，正式契约写 title。只认一个的后果是
        # 分组名整列变空（组还在、标题没了），看起来像「分组没生效」。
        title = item.get("title")
        if title in (None, ""):
            title = item.get("label")
        out["sections"].append({"title": str(title or "")[:24],
                                "fields": [str(key)[:40] for key in fields],
                                "note": str(item.get("note") or "")[:120]})
    if frame:
        out["frame"] = frame[:200]
    return out


def annotate(decl: dict) -> dict:
    """给节点类型补上资源类与展开后的槽位，供类型目录一起下发。"""
    if not isinstance(decl, dict):
        return decl
    cid = class_of(decl.get("id"), decl)
    try:
        spec = flatten(cid)
    except ResourceSpecError:
        return {**decl, "resource": "custom", "resource_problem": "资源模型不可用"}
    return {**decl, "resource": cid, "resource_label": spec.get("label") or cid,
            "resource_chain": spec.get("chain") or [], "slots": spec.get("slots") or {},
            # 这个类型的工具从哪个字段读、能挑哪些候选 —— 前端不用自己猜
            "tools": spec.get("tools") or {}}
