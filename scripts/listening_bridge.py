# -*- coding: utf-8 -*-
"""画布外部接入桥：一个脚本提供 CLI、MCP stdio server 与 Skill 安装。

设计约束：
- MCP 传输使用官方 Python SDK，工具与 REST 逻辑仍集中在本脚本。
- 只访问本机画布 REST API；默认拒绝非回环地址，避免 MCP 客户端把内网服务带出去。
- 写操作靠 API 自己的软删 / 原子写 / 乐观锁；这里不复制第二套存储逻辑。
- ``python scripts/listening_bridge.py`` 即 CLI；``... mcp`` 即 MCP server。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SKILL_SRC = ROOT / "examples" / "skills" / "canvas-ops"
VERSION = "0.3.0"
SERVER_INFO = {"name": "listening-canvas", "title": "画布 MCP", "version": VERSION}

class NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟随跳转，避免本机请求把可选 Token 带去别的主机。"""  # REST 调用不接受 3xx
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

OPENER = urllib.request.build_opener(NoRedirect)

def base_url() -> str:
    raw = (os.getenv("LISTENING_API_URL") or "http://127.0.0.1:" + (os.getenv("SIMPLE_PORT") or "3200")).strip().rstrip("/")
    host = urllib.parse.urlsplit(raw).hostname or ""
    if host not in {"127.0.0.1", "::1", "localhost"} and os.getenv("LISTENING_ALLOW_REMOTE") != "1":
        raise RuntimeError("LISTENING_API_URL 只能是本机回环地址；远程访问请显式设置 LISTENING_ALLOW_REMOTE=1 并自行加鉴权")
    return raw

def token_headers() -> dict[str, str]:
    token = os.getenv("LISTENING_API_TOKEN", "").strip()
    return {"Authorization": "Bearer " + token} if token else {}

def request_timeout() -> float:
    try:
        value = float(os.getenv("LISTENING_TIMEOUT", "20"))
    except ValueError:
        value = 20.0
    return max(1.0, min(value, 300.0))

def request_json(method: str, path: str, payload: Any = None, query: dict | None = None) -> Any:
    query = {k: v for k, v in (query or {}).items() if v is not None}
    url = base_url() + path + (("?" + urllib.parse.urlencode(query)) if query else "")
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Accept": "application/json", **token_headers()}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with OPENER.open(req, timeout=request_timeout()) as res:
            raw = res.read()
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            detail = json.loads(raw.decode("utf-8", "ignore")).get("detail", str(exc))
        except Exception:
            detail = raw.decode("utf-8", "ignore")[:300] or str(exc)
        raise RuntimeError(f"HTTP {exc.code}: {detail}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"连不上画布服务：{exc}") from None
    return json.loads(raw.decode("utf-8", "ignore") or "{}")

def find_node(canvas: dict, node_id: str) -> dict:
    for node in canvas.get("nodes") or []:
        if str(node.get("id")) == node_id:
            return node
    raise RuntimeError(f"节点不存在：{node_id}")

def status_tool(_args: dict) -> dict:
    status = request_json("GET", "/api/status")
    edition = request_json("GET", "/api/edition")
    comfy = request_json("GET", "/api/comfy-status")
    return {"service": status, "edition": edition, "executor": comfy}

def canvases_list_tool(args: dict) -> dict:
    rows = request_json("GET", "/api/canvases", query={
        "kind": args.get("kind"), "project": args.get("project")}).get("canvases", [])
    query = str(args.get("query") or "").strip().lower()
    if query:
        rows = [r for r in rows if query in json.dumps(r, ensure_ascii=False).lower()]
    return {"canvases": rows[: int(args.get("limit", 50))], "total": len(rows)}

def node_add_tool(args: dict) -> dict:
    node = {k: v for k, v in args.items() if k not in {"canvas_id"} and v is not None}
    if "model" in node: apply_model(node, node.pop("model"))
    return request_json("POST", f"/api/canvases/{args['canvas_id']}/nodes", {"node": node})

def node_connect_tool(args: dict) -> dict:
    conn = {"from": args["from"], "to": args["to"]}
    if args.get("id"):
        conn["id"] = args["id"]
    return request_json("POST", f"/api/canvases/{args['canvas_id']}/connections", {"connection": conn})

PATCH_FIELDS = ("title", "name", "text", "prompt", "negative_prompt", "model", "workflow",
                "customModel", "src", "url", "audio", "voice", "seed", "metadata", "x", "y",
                "w", "h", "nodeKind", "imageModel", "aspectRatio", "duration", "minimaxEngine",
                "episode", "images", "history", "segments", "materials", "inputs")


def apply_model(node: dict, model_id: str) -> None:
    """把 model 落到生成真正读的 workflow / customModel.id / imageModel。"""
    want = str(model_id or "").strip()
    if not want:
        raise RuntimeError("model 不能为空")
    if str(node.get("type") or "") == "image":
        node["imageModel"] = want
        return
    label, wf = want, ""
    try:
        data = request_json("GET", "/api/gen/models/presets")
        presets = data.get("presets") if isinstance(data.get("presets"), dict) else data
        for item in [m for g in (presets.get("groups") or []) for m in (g.get("models") or [])]:
            if str(item.get("id")) == want:
                label, wf = str(item.get("label") or want), str(item.get("workflow") or "")
    except Exception:                                  # noqa: BLE001  目录读不到不挡写盘
        pass
    if wf:                                  # 本地模板：换 workflow，清掉外挂模型标记
        node["workflow"] = wf
        node.pop("customModel", None)
    else:
        node["customModel"] = {"id": want, "label": label, "kind": "video"}


def node_patch_tool(args: dict) -> dict:
    canvas = request_json("GET", f"/api/canvases/{args['canvas_id']}").get("canvas", {})
    node = find_node(canvas, str(args["node_id"]))
    patch = dict(args.get("patch") if isinstance(args.get("patch"), dict) else {})
    if not patch:
        raise RuntimeError("patch 不能为空")
    if "model" in patch: apply_model(node, patch.pop("model"))
    for key, value in patch.items():
        if key not in PATCH_FIELDS:
            raise RuntimeError(f"不允许修改字段：{key}")
        node[key] = value
    saved = request_json("PUT", f"/api/canvases/{args['canvas_id']}", {
        "base_updated_at": canvas.get("updated_at"), "nodes": canvas.get("nodes"),
        "connections": canvas.get("connections"), "viewport": canvas.get("viewport"),
    })
    saved_canvas = saved.get("canvas", saved)
    return {"ok": True, "node": node, "updated_at": saved_canvas.get("updated_at"),
            "node_count": len(saved_canvas.get("nodes") or [])}

def generation_submit_tool(args: dict) -> dict:
    payload = {k: v for k, v in args.items() if v is not None}
    return request_json("POST", "/api/gen/tasks", payload)

def task_list_tool(args: dict) -> dict:
    return request_json("GET", "/api/gen/tasks", query={
        "model_id": args.get("model_id"), "limit": args.get("limit", 20)})

def task_cancel_tool(args: dict) -> dict:
    task_id = urllib.parse.quote(str(args["task_id"]), safe="")
    return request_json("POST", f"/api/gen/tasks/{task_id}/cancel")

TOOL_HANDLERS = {
    "listening_status": status_tool,
    "canvases_list": canvases_list_tool,
    "canvas_get": lambda a: request_json("GET", f"/api/canvases/{a['canvas_id']}").get("canvas", {}),
    "canvas_create": lambda a: request_json("POST", "/api/canvases", a),
    "node_add": node_add_tool,
    "node_connect": node_connect_tool,
    "node_patch": node_patch_tool,
    "assets_search": lambda a: request_json("GET", "/api/assets", query=a),
    "models_list": lambda a: request_json("GET", "/api/gen/models", query=a),
    "generation_submit": generation_submit_tool,
    "task_get": lambda a: request_json(
        "GET", f"/api/gen/tasks/{urllib.parse.quote(str(a['task_id']), safe='')}"),
    "task_list": task_list_tool,
    "task_cancel": task_cancel_tool,
}

def obj(required: list[str] | None = None, **props: Any) -> dict:
    return {"type": "object", "properties": props, "required": required or [], "additionalProperties": False}

def fields(kind: str, *names: str) -> dict:
    return {name: {"type": kind} for name in names}

PATCH_SCHEMA = {
    **fields("string", "title", "name", "text", "prompt", "negative_prompt", "model",
             "workflow", "src", "url", "audio", "voice", "nodeKind", "imageModel",
             "aspectRatio", "minimaxEngine"),
    **fields("number", "seed", "x", "y", "duration"), **fields("integer", "episode"),
    **fields("object", "customModel", "metadata"),
    "w": {"type": "number", "minimum": 1}, "h": {"type": "number", "minimum": 1},
    **fields("array", "images", "history", "segments", "materials", "inputs"),
}
NODE_SCHEMA = {**fields("string", "id", "type"), **PATCH_SCHEMA}

TOOLS = [
    {"name": "listening_status", "description": "读取服务状态、版本与 ComfyUI 执行端在线状态",
     "inputSchema": obj()},
    {"name": "canvases_list", "description": "列出画布，可按关键字 / 项目 / 类型过滤",
     "inputSchema": obj(query={"type": "string"}, kind={"type": "string"},
                        project={"type": "string"}, limit={"type": "integer", "minimum": 1, "maximum": 200})},
    {"name": "canvas_get", "description": "读取一台画布的完整 JSON",
     "inputSchema": obj(["canvas_id"], canvas_id={"type": "string"})},
    {"name": "canvas_create", "description": "新建画布", "inputSchema": obj(
        title={"type": "string"}, project={"type": "string"}, kind={"type": "string"},
        icon={"type": "string"}, board_x={"type": "number"}, board_y={"type": "number"})},
    {"name": "node_add", "description": "向画布追加节点（prompt/image/video/audio 等）", "inputSchema": obj(
        ["canvas_id", "type"], canvas_id={"type": "string"}, **NODE_SCHEMA)},
    {"name": "node_connect", "description": "在两个节点之间追加连线（写画布文件；画布页开着时改用 link_nodes，免得覆盖未保存改动）", "inputSchema": obj(
        ["canvas_id", "from", "to"], canvas_id={"type": "string"}, **{"from": {"type": "string"}},
        **{"to": {"type": "string"}}, id={"type": "string"})},
    {"name": "node_patch", "description": "小范围更新节点提示词、标题、坐标或模型绑定；保留其它节点",
     "inputSchema": obj(["canvas_id", "node_id", "patch"], canvas_id={"type": "string"},
                        node_id={"type": "string"}, patch={
                            "type": "object", "properties": PATCH_SCHEMA,
                            "additionalProperties": False, "minProperties": 1})},
    {"name": "assets_search", "description": "搜索手动收录的资产", "inputSchema": obj(
        q={"type": "string"}, kind={"type": "string"}, tag={"type": "string"},
        source={"type": "string"}, category={"type": "string"}, model={"type": "string"},
        prompt={"type": "boolean"}, favorite={"type": "boolean"},
        limit={"type": "integer", "minimum": 1, "maximum": 500},
        offset={"type": "integer", "minimum": 0})},
    {"name": "models_list", "description": "列出统一模型目录", "inputSchema": obj(
        kind={"type": "string"}, provider={"type": "string"}, tag={"type": "string"},
        capability={"type": "string"}, source_kind={"type": "string"},
        billing={"type": "string"}, purpose={"type": "string"}, detail={"type": "boolean"})},
    {"name": "generation_submit", "description": "提交统一生成任务；优先用 model_id 或完整 workflow_json",
     "inputSchema": obj([], model_id={"type": "string"}, prompt={"type": "string"},
                        workflow_json={"type": ["object", "string"]}, workflow={"type": "string"},
                        params={"type": "object"}, vars={"type": "object"}, refs={"type": "object"},
                        snapshot={"type": "object"}, client_id={"type": "string"},
                        type={"type": "string"})},
    {"name": "task_get", "description": "查询生成任务状态与产物",
     "inputSchema": obj(["task_id"], task_id={"type": "string"})},
    {"name": "task_list", "description": "列出最近生成任务，可按模型过滤",
     "inputSchema": obj(model_id={"type": "string"},
                        limit={"type": "integer", "minimum": 1, "maximum": 200})},
    {"name": "task_cancel", "description": "请求取消排队中或运行中的生成任务",
     "inputSchema": obj(["task_id"], task_id={"type": "string"})},
]

# 实况工具（工具表在 `app/live_spec.py`，执行在画布页）：操作「用户正开着的那一屏画布」。
# 不在这里抄第二份名字——并入时排除上面已有的同名工具（REST 版优先），拿不到就整体跳过，
# 单独把这几个脚本搬出去用时 REST 工具照旧可用。
try:
    import live_tools as _live
    _LIVE_NAMES = _live.names()
    TOOLS = TOOLS + _live.as_mcp_tools(exclude={row["name"] for row in TOOLS})
except Exception:                                       # noqa: BLE001  缺 app/ 时降级为纯 REST
    _live, _LIVE_NAMES = None, set()

def call_tool(name: str, args: dict) -> dict:
    if name in _LIVE_NAMES and name not in TOOL_HANDLERS:
        return _live.mcp_call(name, args or {})
    handler = TOOL_HANDLERS.get(name)
    if not handler:
        return {"content": [{"type": "text", "text": f"未知工具：{name}"}], "isError": True}
    try:
        value = handler(args or {})
        text = json.dumps(value, ensure_ascii=False, indent=2)
        return {"content": [{"type": "text", "text": text}], "isError": False}
    except Exception as exc:
        return {"content": [{"type": "text", "text": str(exc)}], "isError": True}

def serve_mcp() -> int:
    try:
        from listening_mcp import run
    except ModuleNotFoundError as exc:
        if exc.name == "mcp":
            raise RuntimeError("缺少官方 MCP SDK：先执行 pip install -r requirements.txt") from None
        raise
    run()
    return 0

def print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))

def mcp_config(_args: argparse.Namespace) -> int:
    print_json({"mcpServers": {"listening": {
        "command": sys.executable, "args": [str(ROOT / "scripts" / "listening_bridge.py"), "mcp"]}}})
    return 0

def skill_install(args: argparse.Namespace) -> int:
    if not SKILL_SRC.is_dir():
        raise RuntimeError("内置 Skill 目录不存在")
    target = Path(args.target or Path.home() / ".codex" / "skills" / "canvas-ops").expanduser().resolve()
    source = SKILL_SRC.resolve()
    guarded = {ROOT.resolve(), Path.cwd().resolve(), Path.home().resolve(), Path(target.anchor)}
    if target in guarded or target == source or target in source.parents or source in target.parents:
        raise RuntimeError(f"拒绝安装到受保护目录：{target}")
    if target.exists() and not args.force:
        raise RuntimeError(f"目标已存在：{target}（加 --force 覆盖）")
    if target.exists() and not target.is_dir():
        raise RuntimeError(f"目标不是目录：{target}")
    if target.exists() and any(target.iterdir()) and not (target / "SKILL.md").is_file():
        raise RuntimeError(f"目标非空且不是 canvas-ops Skill，拒绝覆盖：{target}")
    shutil.copytree(source, target, dirs_exist_ok=True)
    print(f"已安装 Skill：{target}")
    return 0

def skills_pack(args: argparse.Namespace) -> int:
    if not SKILL_SRC.is_dir():
        raise RuntimeError("内置 Skill 目录不存在")
    output = Path(args.output).expanduser()
    if output.suffix.lower() != ".zip":
        output = output.with_suffix(".zip")
    if output.exists() and not args.force:
        raise RuntimeError(f"目标已存在：{output}（加 --force 覆盖）")
    resolved = output.resolve()
    if resolved == SKILL_SRC.resolve() or SKILL_SRC.resolve() in resolved.parents:
        raise RuntimeError("打包产物不能写进 Skill 源目录")
    output.parent.mkdir(parents=True, exist_ok=True)
    shutil.make_archive(str(output.with_suffix("")), "zip", SKILL_SRC)
    print(f"已打包 Skill：{output}")
    return 0

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="画布 CLI / MCP / Skill 接入桥")
    subs = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (("status", "查看服务与执行端状态"), ("config", "输出通用 MCP 配置"),
                            ("mcp", "启动 MCP stdio server"), ("open", "打开画布管理页")):
        item = subs.add_parser(name, help=help_text)
        if name == "open":
            item.add_argument("path", nargs="?", default="/canvas-list.html")
    canvas = subs.add_parser("canvas", help="画布操作")
    canvas_subs = canvas.add_subparsers(dest="action", required=True)
    item = canvas_subs.add_parser("list"); item.add_argument("--query", default="")
    item.add_argument("--kind", default=""); item.add_argument("--project", default="")
    item.add_argument("--limit", type=int, default=100)
    item = canvas_subs.add_parser("get"); item.add_argument("canvas_id")
    item = canvas_subs.add_parser("create"); item.add_argument("--title", default="画布")
    item.add_argument("--project", default=""); item.add_argument("--kind", default="h3")
    item = subs.add_parser("assets", help="搜索资产"); item.add_argument("--query", default="")
    item.add_argument("--kind", default=""); item.add_argument("--limit", type=int, default=20)
    item = subs.add_parser("models", help="列出模型目录"); item.add_argument("--kind", default="")
    item.add_argument("--source-kind", default=""); item.add_argument("--purpose", default="")
    item.add_argument("--detail", action="store_true")
    task = subs.add_parser("task", help="查询或取消生成任务")
    task_subs = task.add_subparsers(dest="action", required=True)
    item = task_subs.add_parser("list"); item.add_argument("--model-id", default=""); item.add_argument("--limit", type=int, default=20)
    item = task_subs.add_parser("get"); item.add_argument("task_id")
    item = task_subs.add_parser("cancel"); item.add_argument("task_id")
    item = subs.add_parser("skills-install", help="安装内置 Skill")
    item.add_argument("--target"); item.add_argument("--force", action="store_true")
    item = subs.add_parser("skills-pack", help="打包内置 Skill")
    item.add_argument("--output", default=str(Path.home() / "Downloads" / "canvas-ops.zip"))
    item.add_argument("--force", action="store_true")
    return parser

def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "mcp": return serve_mcp()
        if args.command == "config": return mcp_config(args)
        if args.command == "skills-install": return skill_install(args)
        if args.command == "skills-pack": return skills_pack(args)
        if args.command == "status": print_json(status_tool({})); return 0
        if args.command == "open":
            webbrowser.open(base_url() + args.path)
            return 0
        if args.command == "assets":
            print_json(request_json("GET", "/api/assets", query={
                "q": args.query, "kind": args.kind, "limit": args.limit}))
            return 0
        if args.command == "models":
            print_json(request_json("GET", "/api/gen/models", query={
                "kind": args.kind, "source_kind": args.source_kind,
                "purpose": args.purpose, "detail": args.detail or None}))
            return 0
        if args.command == "canvas":
            if args.action == "list":
                print_json(canvases_list_tool({
                    "query": args.query, "kind": args.kind, "project": args.project,
                    "limit": args.limit}))
            elif args.action == "get":
                print_json(request_json("GET", f"/api/canvases/{args.canvas_id}"))
            else:
                print_json(request_json("POST", "/api/canvases", {
                    "title": args.title, "project": args.project, "kind": args.kind}))
            return 0
        if args.command == "task":
            if args.action == "list":
                print_json(task_list_tool({"model_id": args.model_id, "limit": args.limit}))
            elif args.action == "get":
                print_json(TOOL_HANDLERS["task_get"]({"task_id": args.task_id}))
            else:
                print_json(task_cancel_tool({"task_id": args.task_id}))
        return 0
    except (RuntimeError, OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

if __name__ == "__main__":
    raise SystemExit(main())
