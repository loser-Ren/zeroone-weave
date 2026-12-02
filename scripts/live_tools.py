# -*- coding: utf-8 -*-
"""实况工具的外部入口：给 MCP / CLI 用，把调用转给正在运行的画布页。

**为什么不是另一套工具**：工具表在 `app/live_spec.py`（唯一来源），执行在页面
（`static/js/canvas-live-bridge.js`）。这里只做三件事：找令牌、打本机
`POST /api/live/tool`、把返回包成 MCP 的 `{content, isError}`。

令牌从哪来：`data/live_bridge.json`（服务端第一次要用时自己生成，权限 0600）。
找不到就把话说清楚——比 silent 401 好排查得多。

CLI：
    python scripts/live_tools.py status
    python scripts/live_tools.py token
    python scripts/live_tools.py state
    python scripts/live_tools.py call node_create "{\\"node_type\\":\\"prompt\\",\\"text\\":\\"hi\\"}"
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class LiveError(RuntimeError):
    """实况桥侧失败：message 直接给模型 / 用户看。"""


def data_dir() -> Path:
    """与服务端 `config.DATA_DIR` 同一套口径，别在这里另发明一个路径。"""
    explicit = (os.getenv("SIMPLE_DATA_DIR") or "").strip()
    if explicit:
        return Path(explicit).expanduser()
    home = (os.getenv("SIMPLE_HOME") or "").strip()
    return (Path(home).expanduser() if home else ROOT) / "data"


def token() -> str:
    """桥令牌。环境变量优先（容器 / 多实例场景），否则读数据目录里的配置文件。"""
    from_env = (os.getenv("LISTENING_LIVE_TOKEN") or "").strip()
    if from_env:
        return from_env
    file = data_dir() / "live_bridge.json"
    try:
        return str(json.loads(file.read_text(encoding="utf-8")).get("token") or "")
    except (OSError, ValueError):
        raise LiveError("还没生成实时桥令牌：先启动一次画布服务（或打开画布页），"
                        f"它会写 {file}") from None


def base_url() -> str:
    # 跟着服务端口走：写死 3200 会让改过端口的用户永远连不上（同 listening_bridge）
    default = "http://127.0.0.1:%s" % (os.getenv("SIMPLE_PORT") or "3200")
    raw = (os.getenv("LISTENING_API_URL") or default).strip().rstrip("/")
    host = urllib.parse.urlsplit(raw).hostname or ""
    if host not in {"127.0.0.1", "::1", "localhost"} and os.getenv("LISTENING_ALLOW_REMOTE") != "1":
        raise LiveError("LISTENING_API_URL 只能是本机回环地址")
    return raw


def request(method: str, path: str, payload: Any = None, timeout: float = 60.0) -> dict[str, Any]:
    url = base_url() + path
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Accept": "application/json", "X-Live-Token": token()}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            raw = res.read()
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            detail = json.loads(raw.decode("utf-8", "ignore")).get("error") or str(exc)
        except Exception:                               # noqa: BLE001  非 JSON 也要有话说
            detail = raw.decode("utf-8", "ignore")[:300] or str(exc)
        raise LiveError(detail) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise LiveError(f"连不上画布服务（{base_url()}）：先启动 python run.py，"
                        f"或在画布页确认服务在线。原始错误：{exc}") from None
    return json.loads(raw.decode("utf-8", "ignore") or "{}")


def call(name: str, args: dict[str, Any] | None = None) -> Any:
    """执行一个实况工具，失败抛 LiveError（中文，可直接回给模型）。"""
    payload = dict(args or {})
    client = str(payload.pop("client_id", "") or "")
    body = request("POST", "/api/live/tool", {"name": name, "input": payload,
                                              "client_id": client})
    if not body.get("ok"):
        raise LiveError(str(body.get("error") or f"{name} 调用失败"))
    return body.get("result")


def as_mcp_tools(exclude: set[str] | None = None) -> list[dict[str, Any]]:
    """把 app/live_spec.py 的工具表转成 MCP 的 tools/list 形状。"""
    from app import live_spec                            # 延迟导入：不做成硬依赖

    skip = exclude or set()
    return [{"name": row["name"], "description": row["description"],
             "inputSchema": row["inputSchema"]}
            for row in live_spec.TOOLS if row["name"] not in skip]


def names() -> set[str]:
    from app import live_spec

    return set(live_spec.NAMES)


def mcp_call(name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    """包成 MCP 的 content / isError，给 listening_mcp 的 stdio 服务用。"""
    try:
        value = call(name, args or {})
    except LiveError as exc:
        return {"content": [{"type": "text", "text": str(exc)}], "isError": True}
    return {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False, indent=2)}],
            "isError": False}


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    action = args[0] if args else "status"
    try:
        if action == "token":
            print(token())
            return 0
        if action == "status":
            print(json.dumps(request("GET", "/api/live/status", timeout=10), ensure_ascii=False, indent=2))
            return 0
        if action == "state":
            print(json.dumps(call("canvas_state", {}), ensure_ascii=False, indent=2))
            return 0
        if action == "call":
            if len(args) < 2:
                raise LiveError("用法：call <工具名> [JSON 参数]")
            payload = json.loads(args[2]) if len(args) > 2 else {}
            print(json.dumps(call(args[1], payload), ensure_ascii=False, indent=2))
            return 0
        raise LiveError(f"不认识的命令：{action}（可用：status / token / state / call）")
    except (LiveError, ValueError, json.JSONDecodeError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
