# -*- coding: utf-8 -*-
# hardcode-audit: data-layer —— 参数类型表与工具清单是数据，不是端点/模型表。
"""画布工具 → OpenAI function 形状（原生 function calling 的「浏览器执行」那一半）。

**为什么要有这层**（2026-11-23 现场）：上游支持 `tools` 参数时，模型只拿到
`agent_server_tools` 那 6 个服务端工具（任务中心 / 模型目录 / 生成提交），
画布工具（`node.get` / `prompt.set` / `flow.batch` …）却只存在于**正文协议**里
（```agent-tool 围栏）。于是模型照着围栏名去编一个叫 `agent-tool` 的函数，
服务端白名单里没有它 → 每个动作都被拒成「工具未开放给这个助手」，
界面上就是「读也被拒、生成也被拒」，画布一次都动不了。

这里把 `agent_protocol.TOOL_ARGS` / `TOOL_USAGE` / `agent_store.TOOL_GROUPS`
这**同一份**工具定义转成 JSON Schema，不另抄一张表：加工具只改 `TOOL_ARGS`。
执行权仍在浏览器（`__cagent.runTool`）——provider 只把这类调用转成 step 事件，
前端执行完带 `tool_results` 回来续跑，与正文协议同一条路。

**不渲染 `ui.ask`**：它不是动作，解析器会把它转成确认卡表单；当成函数下发会让
模型以为调用它会「做点什么」。见 `agent_store.NON_EXECUTABLE_TOOLS`。
"""
from __future__ import annotations

from typing import Any

from . import agent_protocol as proto
from . import agent_store

# 参数类型表：只登记从名字看不出来的那些。变量名 → JSON Schema 类型。
_ARRAY_PARAMS = frozenset({"node_ids", "nodes", "shots", "stages", "materials", "groups"})
_OBJECT_PARAMS = frozenset({"params", "edits", "rect"})
_NUMBER_PARAMS = frozenset({"x", "y", "dx", "dy", "count", "limit", "seed", "duration",
                             "scale", "seconds", "multiplier"})
_BOOL_PARAMS = frozenset({"wait", "auto_run", "multi", "checked"})

# 权限位 → 工具分组。分组表在 agent_store.TOOL_GROUPS（read/write/delete）。
_GROUP_CAP = {"read": "read", "write": "write", "delete": "delete"}


def _type_of(name: str) -> str:
    if name in _ARRAY_PARAMS or name.endswith("_ids"):
        return "array"
    if name in _OBJECT_PARAMS:
        return "object"
    if name in _NUMBER_PARAMS:
        return "number"
    if name in _BOOL_PARAMS:
        return "boolean"
    return "string"


def _tokens(spec: str) -> list[tuple[str, bool]]:
    """`node_id? | node_ids!, params!` → `[(node_id, False), (node_ids, False), (params, True)]`。

    逗号分参数，同一段里 `|` 分「二选一」。二选一组里的 `!` 不当必填：标上去就
    变成「必须同时给 node_id 和 node_ids」，是永远满足不了的 schema。
    """
    out: list[tuple[str, bool]] = []
    for chunk in str(spec or "").split(","):
        names = [part.strip().rstrip("!?").strip() for part in chunk.split("|")]
        group = len([name for name in names if name]) > 1
        for part in chunk.split("|"):
            name = part.strip().rstrip("!?").strip()
            if not name or any(name == seen for seen, _ in out):
                continue
            out.append((name, part.strip().endswith("!") and not group))
    return out


def _schema(name: str) -> dict[str, Any]:
    """一个工具的参数 schema + 中文说明（说明里保留 `name! / name?` 的紧凑口径）。"""
    spec = str(proto.TOOL_ARGS.get(name) or "")
    props: dict[str, Any] = {}
    required: list[str] = []
    for param, needed in _tokens(spec):
        props[param] = {"type": _type_of(param)}
        if needed:
            required.append(param)
    out: dict[str, Any] = {"type": "object", "properties": props}
    if required:
        out["required"] = required
    return out


def _description(name: str) -> str:
    usage = str(proto.TOOL_USAGE.get(name) or "").strip()
    spec = str(proto.TOOL_ARGS.get(name) or "").strip()
    if not spec:
        return usage
    # 「省略 node_id 就作用于当前选中节点」这句只对真带 node_id 的工具成立，
    # 挂在 node.connect / flow.batch 上会把模型带偏。
    tail = "（? 可省" + ("；省略 node_id 时作用于当前选中节点" if "node_id" in spec else "") + "）"
    return f"{usage}。参数：{spec}{tail}"


def allowed_groups(agent: dict[str, Any]) -> set[str]:
    """这个助手的权限位能开哪几组工具（默认 read/write 开、delete 关）。"""
    caps = agent.get("capabilities") if isinstance(agent.get("capabilities"), dict) else {}
    groups = {"read"} if caps.get("read", True) else set()
    if caps.get("write", True):
        groups.add("write")
    if caps.get("delete", False):
        groups.add("delete")
    return groups


def available(agent: dict[str, Any]) -> list[dict[str, Any]]:
    """本次会话要下发给模型的画布工具（OpenAI function 形状）。"""
    groups = allowed_groups(agent)
    rows: list[dict[str, Any]] = []
    for name in sorted(proto.TOOL_ARGS):
        if name in agent_store.NON_EXECUTABLE_TOOLS:
            continue
        if name not in proto.CANVAS_TOOLS:
            continue                      # 没有前端执行分支的名字不下发
        if _GROUP_CAP.get(str(agent_store.TOOL_GROUPS.get(name) or "")) not in groups:
            continue
        rows.append({"type": "function", "function": {
            "name": name,
            "description": _description(name),
            "parameters": _schema(name),
        }})
    return rows


def names(agent: dict[str, Any]) -> list[str]:
    """本次实际下发的画布工具名（执行时校验用）。"""
    return [row["function"]["name"] for row in available(agent)]
