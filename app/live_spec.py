# -*- coding: utf-8 -*-
"""画布实况工具表：外部 AI 能对「用户正开着的那一屏画布」做什么。

这一份是**唯一来源**：`app/live_bridge.py` 拿它校验与分派，`scripts/live_tools.py`
拿它拼 MCP 的 `tools/list`。加工具只改这里 + 页面执行器（`static/js/canvas-live-bridge.js`）
的一处 `case`，别在 MCP 里再抄一份名字。

每条工具有两个方向：

- `local=True`：服务端自己就能做（开浏览器、查任务账、列画布），不用页面在场。
- `local=False`：必须推给页面，在内存 state 上执行（改节点、连线、排版、触发生成）。
  没连页面时这类调用要**明确报错**，不能假装成功——这是这一层最容易骗人的地方。

字段口径跟画布 JSON 一致（`id/type/x/y/w/h/prompt/name`，连线 `from/to`），
不要在这里另起一套命名。
"""
from __future__ import annotations

from typing import Any

def _obj(required: list[str] | None = None, **props: Any) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required or [],
            "additionalProperties": False}

def _str(desc: str = "", **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "string"}
    if desc:
        out["description"] = desc
    out.update(extra)
    return out

def _num(desc: str = "") -> dict[str, Any]:
    return {"type": "number", **({"description": desc} if desc else {})}

NODE_TYPES = ["prompt", "image", "video", "audio"]

_ITEM = _obj(["text"], text=_str("节点提示词 / 正文"), name=_str("节点标题"),
             x=_num("横坐标"), y=_num("纵坐标"))

TOOLS: list[dict[str, Any]] = [
    {"name": "canvas_open", "local": True,
     "description": "在系统默认浏览器里打开指定画布页（可直接带 canvas_id），并自动接上实时桥。"
                    "用户说「打开画布 / 回到画布」时先用它。",
     "inputSchema": _obj(canvas_id=_str("画布 id；留空打开最近一屏"))},
    {"name": "canvas_state", "local": False,
     "description": "读取当前这一屏画布的节点、连线、选区与视口（提示词会被截断到 200 字）。"
                    "**改画布之前先读一次**，不要凭记忆操作。",
     "inputSchema": _obj(limit={"type": "integer", "minimum": 1, "maximum": 200})},
    {"name": "canvas_selection", "local": False,
     "description": "读取当前选中的节点（用户说「这个 / 选中的」时用它，别去猜节点 id）。",
     "inputSchema": _obj()},
    {"name": "node_list", "local": False,
     "description": "按关键字 / 类型检索节点，返回 id、名称、坐标与提示词摘要。",
     "inputSchema": _obj(query=_str("关键字（名称或提示词）"), type={"type": "string", "enum": NODE_TYPES},
                         limit={"type": "integer", "minimum": 1, "maximum": 60})},
    {"name": "node_get", "local": False,
     "description": "读取单个节点的完整字段（含素材、历史、生成参数）。",
     "inputSchema": _obj(node_id=_str("节点 id；留空取当前选中"))},
    {"name": "node_create", "local": False,
     "description": "新建一个节点。prompt=提示词卡，image=生图节点，video=视频节点，audio=配音节点；"
                    "type_id 传自定义类型 id（如 local.video-compose 视频合成台）时优先按它建。"
                    "connect_from 传上游节点 id 会自动连线。",
     "inputSchema": _obj([], type_id=_str("自定义节点类型 id；给了就不看 node_type"),
                         node_type={"type": "string", "enum": NODE_TYPES},
                         text=_str("节点正文 / 提示词"), name=_str("节点标题"),
                         x=_num("横坐标；留空落在选中节点右侧"), y=_num("纵坐标"),
                         connect_from=_str("上游节点 id"),
                         materials={"type": "array", "items": {"type": "string"},
                                    "description": "参考图 URL 列表（仅 image 节点）"})},
    {"name": "node_create_many", "local": False,
     "description": "批量新建提示词节点，用于大纲、分镜表、头脑风暴。默认向右排，间距 40~80px。",
     "inputSchema": _obj(["items"], items={"type": "array", "minItems": 1, "items": _ITEM},
                         x=_num("起始横坐标"), y=_num("起始纵坐标"),
                         gap={"type": "number", "minimum": 0, "maximum": 400},
                         direction={"type": "string", "enum": ["row", "column"]})},
    {"name": "node_update", "local": False,
     "description": "更新节点文字、标题或其它可写字段（不整份覆盖画布）。",
     "inputSchema": _obj(["node_id"], node_id=_str("节点 id；留空取当前选中"),
                         text=_str("新的提示词 / 正文"), name=_str("新的标题"),
                         patch={"type": "object", "description": "其它字段（model/seed/aspectRatio 等）",
                                "additionalProperties": True})},
    {"name": "node_move", "local": False,
     "description": "移动一个或多个节点，支持绝对坐标或 dx/dy 偏移。排版时用它，别让节点重叠。",
     # id / node_id 都收：别的工具一律叫 node_id，模型很容易顺手写成 node_id，
     # 为这个卡一次调用不值得（required 里两项都不写死，交给页面判断给了哪个）。
     "inputSchema": _obj(["items"], items={"type": "array", "minItems": 1, "items": _obj(
         [], id=_str("节点 id（也接受 node_id）"), node_id=_str("节点 id"),
         x=_num("横坐标"), y=_num("纵坐标"),
         dx=_num("横向偏移"), dy=_num("纵向偏移"))})},
    {"name": "node_resize", "local": False,
     "description": "调整节点宽高（卡片尺寸，不改画面比例）。",
     "inputSchema": _obj(["node_id", "w", "h"], node_id=_str("节点 id；留空取当前选中"),
                         w={"type": "number", "minimum": 1}, h={"type": "number", "minimum": 1})},
    {"name": "node_delete", "local": False,
     "description": "删除节点及其连线。画布有备份可恢复，但删除前仍要向用户交代清楚删了哪几个。",
     "inputSchema": _obj(["node_ids"], node_ids={"type": "array", "minItems": 1,
                                                 "items": {"type": "string"}})},
    {"name": "link_nodes", "local": False,
     "description": "在**当前打开的画布页**上批量连线（上游 → 下游）。REST 的 node_connect 写的是磁盘文件，"
                    "页面开着时用这个，免得覆盖用户未保存的改动。方向错了生成就拿不到参考素材。",
     "inputSchema": _obj(["connections"], connections={"type": "array", "minItems": 1, "items": _obj(
         ["from", "to"], **{"from": _str("上游节点 id")}, **{"to": _str("下游节点 id")})})},
    {"name": "node_select", "local": False,
     "description": "设置画布当前选中的节点，便于用户接着看或接着改。基线是单选，"
                    "传多个只有第一个生效（返回值的 selected 会如实告诉你选中了谁）。",
     "inputSchema": _obj(ids={"type": "array", "items": {"type": "string"}})},
    {"name": "node_focus", "local": False,
     "description": "把视口对准某个节点并选中它（用户说「让我看看这个」）。",
     "inputSchema": _obj(["node_id"], node_id=_str("节点 id"))},
    {"name": "viewport_set", "local": False,
     "description": "设置视口（x/y 平移，s 缩放）。一般用 node_focus 或 viewport_fit 就够。",
     "inputSchema": _obj(x=_num(), y=_num(), s={"type": "number", "minimum": 0.1, "maximum": 4})},
    {"name": "viewport_fit", "local": False,
     "description": "缩放到刚好装下整屏画布（全貌概览）。",
     "inputSchema": _obj()},
    {"name": "node_generate", "local": False,
     "description": "对某个节点点下「生成」（等同用户点卡片上的生成按钮）：用的是该节点当前的提示词、"
                    "模型与上游素材。**画幅 / 清晰度 / 时长 / 种子可以在这里一次给全**，"
                    "等价于用户在参数面板上改完再点生成；不给就用节点当前值。"
                    "提交后立即返回 task_id，进度用 generation_status{task_id} 查。",
     "inputSchema": _obj(["node_id"], node_id=_str("节点 id；留空取当前选中"),
                          prompt=_str("可选：提交前替换该节点提示词"),
                          model=_str("可选：模型 id（目录里的 id 或短名）"),
                          aspect_ratio=_str("可选：画幅，如 16:9 (Widescreen) / 9:16 (Portrait Widescreen)"),
                          megapixels=_num("可选：清晰度（MP），如 0.7 / 1.0 / 1.5"),
                          duration=_num("可选：时长（秒）"),
                          seed={"type": "integer", "description": "可选：种子"})},
    {"name": "flow_create", "local": False,
     "description": "一次建好一条能立刻跑的生成链：一个生图/视频节点（提示词写在它自己身上）"
                    "＋参考素材连线。reference_ids 里的节点会作为参考图/视频连上去；"
                    "auto_run=true 会立刻触发生成。需要一张可见的提示词草稿卡时传 prompt_card=true。",
     "inputSchema": _obj(["prompt"], prompt=_str("提示词（会写进生成节点，生成只读这一份）"),
                          mode={"type": "string", "enum": ["image", "video"], "description": "默认 image"},
                          name=_str("生成节点标题"), x=_num("起始横坐标"), y=_num("起始纵坐标"),
                          reference_ids={"type": "array", "items": {"type": "string"},
                                         "description": "作为参考素材的上游节点 id"},
                          params={"type": "object", "additionalProperties": True,
                                  "description": "建完立刻套用的生成参数（model / aspectRatio / "
                                                 "megapixels / duration / seed），不走这一步就只能用默认档"},
                          prompt_card={"type": "boolean", "description": "同时建一张提示词草稿卡并连线"},
                          auto_run={"type": "boolean", "description": "建完立刻触发生成"})},
    {"name": "generation_status", "local": True,
     "description": "查询生成任务账（最近任务、排队 / 运行 / 成功 / 失败与产物地址）。"
                    "刚点完 node_generate 时优先用返回的 task_id；只有节点 id 时用 node_id 过滤"
                    "——画布模板任务的 model_id 是 `template/<模板名>`，按模型 id 反查会漏。",
     "inputSchema": _obj(task_id=_str("指定任务 id"), model_id=_str("按模型过滤"),
                         node_id=_str("按画布节点 id 过滤（提交时记下的 snapshot.node_id）"),
                         canvas_id=_str("按画布 id 过滤"),
                         limit={"type": "integer", "minimum": 1, "maximum": 100})},
    {"name": "canvas_tools", "local": False,
     "description": "列出画布编排工具（内置助手同一套执行器支持的动作名）。"
                    "先用它看看还剩哪些能力，再决定要不要用 canvas_agent_tool 调。",
     "inputSchema": _obj()},
    {"name": "canvas_agent_tool", "local": False,
     "description": "执行任意画布编排动作（与内置助手的执行器同一个入口）：node.set_params / "
                    "node.copy / node.group / node.generate_many / flow.batch / assets.save / "
                    "prompt.set / h3.lint / pipeline.start 等。上面 19 个专用工具没有覆盖到的"
                    "界面能力从这里走；name 用 canvas_tools 列出的名字，args 按该动作自己的参数。",
     "inputSchema": _obj(["name"], name=_str("动作名，如 node.set_params"),
                          args={"type": "object", "additionalProperties": True,
                                "description": "该动作的参数对象"})},
]

BY_NAME: dict[str, dict[str, Any]] = {row["name"]: row for row in TOOLS}
NAMES: list[str] = [row["name"] for row in TOOLS]
LOCAL_NAMES = frozenset(row["name"] for row in TOOLS if row.get("local"))
WRITE_NAMES = frozenset({"node_create", "node_create_many", "node_update", "node_move",
                         "node_resize", "node_delete", "link_nodes", "node_select",
                         "node_focus", "viewport_set", "node_generate", "flow_create",
                         # 通用转发：透传的动作可能写画布（node.copy / assets.save ...），
                         # 按写类算，只读模式下一律不下发。
                         "canvas_agent_tool"})


def schema_of(name: str) -> dict[str, Any]:
    row = BY_NAME.get(name)
    if not row:
        raise KeyError(name)
    return row["inputSchema"]


def require(name: str) -> dict[str, Any]:
    """工具不存在时给一句能照着改的话，不抛 KeyError 给模型看。"""
    row = BY_NAME.get(str(name or "").strip())
    if not row:
        raise ValueError(f"未知的画布实况工具：{name}；可用：{', '.join(NAMES)}")
    return row
