# -*- coding: utf-8 -*-
"""实时桥测试：工具表契约、令牌、无页面时的诚实报错、tool_call 往返。

不启浏览器、不联网：页面用一条线程模拟（从队列取 tool_call，再回 resolve），
所以这里测的是「分派机制」本身，不测 DOM 执行——那部分靠 `scripts/cdp_shot.py`
的真机流程验收（见 README「实况桥」一节）。

运行：python tests/test_live_bridge.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TEMP_ROOT = Path(tempfile.mkdtemp(prefix="libtvs_live_test_"))
os.environ["SIMPLE_HOME"] = ""
os.environ["SIMPLE_DATA_DIR"] = str(TEMP_ROOT / "data")
os.environ["SIMPLE_CANVAS_DIR"] = str(TEMP_ROOT / "data" / "canvases")
os.environ["SIMPLE_ASSET_DIR"] = str(TEMP_ROOT / "assets")
os.environ["SIMPLE_LOG_DIR"] = str(TEMP_ROOT / "logs")
os.environ["SIMPLE_PREVIEW_DIR"] = str(TEMP_ROOT / "data" / "previews")
os.environ["SIMPLE_OPEN_BROWSER"] = "0"

from app import live_bridge, live_spec  # noqa: E402


class ToolTableTests(unittest.TestCase):
    """工具表是唯一来源：名字不重、必填字段在、写名单是子集。"""

    def test_names_unique(self):
        self.assertEqual(len(live_spec.NAMES), len(set(live_spec.NAMES)))

    def test_required_fields_declared(self):
        for row in live_spec.TOOLS:
            schema = row["inputSchema"]
            self.assertEqual(schema["type"], "object", row["name"])
            props = schema.get("properties") or {}
            for key in schema.get("required") or []:
                self.assertIn(key, props, f"{row['name']} 的必填字段 {key} 没在 properties 里")
            self.assertTrue(row["description"].strip(), f"{row['name']} 缺描述")

    def test_write_names_are_real_tools(self):
        self.assertTrue(live_spec.WRITE_NAMES)
        self.assertLessEqual(live_spec.WRITE_NAMES, set(live_spec.NAMES))

    def test_unknown_tool_message(self):
        with self.assertRaises(ValueError) as ctx:
            live_spec.require("node_teleport")
        self.assertIn("未知的画布实况工具", str(ctx.exception))

    def test_local_tools_are_server_side(self):
        """local 工具必须真的有服务端实现，否则调用会 500。"""
        for name in live_spec.LOCAL_NAMES:
            self.assertIn(name, live_bridge._LOCAL, f"{name} 标了 local 却没有实现")

    def test_agent_passthrough_is_write(self):
        """通用编排转发必须算写类：它能把任意动作透传到画布（含 assets.save）。"""
        row = live_spec.require("canvas_agent_tool")
        self.assertIn("canvas_agent_tool", live_spec.WRITE_NAMES)
        self.assertEqual(row["inputSchema"]["required"], ["name"])
        self.assertNotIn("canvas_tools", live_spec.WRITE_NAMES)
        # 消息里提到的「19 个专用工具」如果对不上，schema 描述就在骗模型
        dedicated = [name for name in live_spec.NAMES
                     if name not in ("canvas_tools", "canvas_agent_tool")]
        self.assertEqual(len(dedicated), 19)


class GenerationStatusTests(unittest.TestCase):
    """按节点查任务：外部 agent 点完生成只知道节点 id（不知道模型/任务号）。"""

    def setUp(self):
        from app import tasks
        self.tasks = tasks
        stamp = time.time()
        self.fake = {
            "id": "task_probe_node", "task_id": "task_probe_node", "status": "succeeded",
            "type": "comfy", "provider": "comfy-local", "model_id": "template/probe",
            "created_at": stamp, "request": {"snapshot": {"canvas_id": "canvas_probe",
                                                          "node_id": "node_probe"}},
            "result": {"videos": ["/assets/output/probe.mp4"]},
        }
        self.tasks.TASKS["task_probe_node"] = dict(self.fake)

    def tearDown(self):
        self.tasks.TASKS.pop("task_probe_node", None)

    def test_filter_by_node(self):
        out = live_bridge.call("generation_status", {"node_id": "node_probe"})
        self.assertEqual(out["total"], 1)
        self.assertEqual(out["tasks"][0]["task_id"], "task_probe_node")
        self.assertEqual(out["tasks"][0]["node_id"], "node_probe")

    def test_filter_by_canvas_and_miss(self):
        self.assertEqual(live_bridge.call(
            "generation_status", {"canvas_id": "canvas_probe"})["total"], 1)
        self.assertEqual(live_bridge.call(
            "generation_status", {"node_id": "node_other"})["total"], 0)


class TokenTests(unittest.TestCase):

    def test_token_persisted_and_stable(self):
        first = live_bridge.token()
        self.assertTrue(first.startswith("live-"))
        self.assertEqual(first, live_bridge.token(), "同一进程里令牌不该变")
        store = live_bridge.config_path()
        self.assertTrue(store.is_file(), "令牌要落盘，MCP 脚本才读得到")
        self.assertEqual(json.loads(store.read_text(encoding="utf-8"))["token"], first)

    def test_authorized_rejects_empty(self):
        live_bridge.token()
        self.assertFalse(live_bridge.authorized(""))
        self.assertFalse(live_bridge.authorized("live-deadbeef"))
        self.assertTrue(live_bridge.authorized(live_bridge.token()))


def detach_all() -> None:
    """清掉上一条用例留下的页面连接：模块级单例会跨用例残留。"""
    for row in live_bridge.health()["pages"]:
        live_bridge.detach(row["client_id"])


class DispatchTests(unittest.TestCase):

    def setUp(self):
        detach_all()

    def tearDown(self):
        detach_all()

    def test_no_page_write_fails_loudly(self):
        with self.assertRaises(live_bridge.BridgeError) as ctx:
            live_bridge.call("node_create", {"node_type": "prompt", "text": "x"})
        self.assertIn("没有已连接的画布页面", str(ctx.exception))

    def test_missing_required_argument(self):
        with self.assertRaises(live_bridge.BridgeError) as ctx:
            live_bridge.call("node_move", {})
        self.assertIn("缺少参数", str(ctx.exception))

    def test_roundtrip_with_fake_page(self):
        """tool_call 推到页面、页面回结果、调用方拿到值——这是整条链路的核心。"""
        client_id, box = live_bridge.attach(canvas_id="c1", title="测试画布")
        seen: list[dict] = []

        def fake_page():
            event, payload = box.get(timeout=5)
            seen.append({"event": event, "payload": payload})
            live_bridge.resolve(client_id, payload["requestId"],
                                {"ok": True, "echo": payload["name"]})

        worker = threading.Thread(target=fake_page, daemon=True)
        worker.start()
        result = live_bridge.call("canvas_state", {"limit": 5}, client_id)
        worker.join(timeout=5)
        self.assertEqual(result, {"ok": True, "echo": "canvas_state"})
        self.assertEqual(seen[0]["event"], "tool_call")
        self.assertEqual(seen[0]["payload"]["input"], {"limit": 5})

    def test_page_reports_state(self):
        client_id, _box = live_bridge.attach()
        live_bridge.update_state(client_id, {"canvas_id": "abc", "title": "画布A",
                                             "nodes": [{"id": "n1"}], "connections": []})
        state = live_bridge.page_state(client_id)
        self.assertEqual(state["canvas_id"], "abc")
        self.assertEqual(len(state["nodes"]), 1)
        health = live_bridge.health()
        self.assertTrue(health["has_canvas"])
        self.assertIn(client_id, [row["client_id"] for row in health["pages"]])

    def test_detach_fails_pending_calls(self):
        client_id, box = live_bridge.attach()
        errors: list[str] = []

        def caller():
            try:
                live_bridge.call("canvas_state", {}, client_id)
            except live_bridge.BridgeError as exc:
                errors.append(str(exc))

        worker = threading.Thread(target=caller, daemon=True)
        worker.start()
        box.get(timeout=5)                      # 模拟页面收到了 tool_call
        live_bridge.detach(client_id)
        worker.join(timeout=5)
        self.assertTrue(errors, "页面断开后挂起的调用必须失败，不能一直等")
        self.assertIn("已断开", errors[0])

    def test_page_error_is_surfaced(self):
        client_id, box = live_bridge.attach()

        def fake_page():
            _event, payload = box.get(timeout=5)
            live_bridge.resolve(client_id, payload["requestId"], error="页面拦下了这次生成：提示词是空的")

        threading.Thread(target=fake_page, daemon=True).start()
        with self.assertRaises(live_bridge.BridgeError) as ctx:
            live_bridge.call("node_generate", {"node_id": "n1"}, client_id)
        self.assertIn("提示词是空的", str(ctx.exception))

    def test_stale_page_is_not_used(self):
        """页面被强杀时 TCP 可能几分钟不报错。没有心跳就得当场判死，
        否则每次调用都要白等满 30 秒——实测踩过。"""
        client_id, box = live_bridge.attach()
        with live_bridge._LOCK:                       # 直接把心跳时间拨回 5 分钟前
            live_bridge._CLIENTS[client_id].seen = time.time() - 300
        with self.assertRaises(live_bridge.BridgeError) as ctx:
            live_bridge.call("canvas_state", {}, client_id)
        self.assertIn("已经掉线", str(ctx.exception))
        self.assertTrue(box.empty(), "判死的页面不该再收到 tool_call")

    def test_silent_page_is_dropped_after_timeout(self):
        """等了很久一次心跳都没有：页面是真没了，清掉它，别让下一次调用再白等。"""
        client_id, _box = live_bridge.attach()
        old = live_bridge.TOOL_TIMEOUT
        live_bridge.TOOL_TIMEOUT = 0.3
        try:
            with self.assertRaises(live_bridge.BridgeError) as ctx:
                live_bridge.call("canvas_state", {}, client_id)
        finally:
            live_bridge.TOOL_TIMEOUT = old
        self.assertIn("掉线", str(ctx.exception))
        self.assertFalse(live_bridge.alive(client_id))
        self.assertEqual(live_bridge.health()["clients"], 0)

    def test_heartbeat_keeps_page_alive(self):
        client_id, _box = live_bridge.attach()
        with live_bridge._LOCK:
            live_bridge._CLIENTS[client_id].seen = time.time() - 300
        live_bridge.touch(client_id)                  # 相当于收到一次 /api/live/ping
        self.assertTrue(live_bridge.alive(client_id))
        self.assertTrue(live_bridge.health()["has_canvas"])


class McpMergeTests(unittest.TestCase):
    """MCP 工具表里能看见实况工具，且只读模式会把写工具摘掉。"""

    def setUp(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import listening_bridge

        self.bridge = listening_bridge
        from app import mcp_server

        self.mcp = mcp_server

    def test_live_tools_merged_without_duplicates(self):
        names = [row["name"] for row in self.bridge.TOOLS]
        self.assertEqual(len(names), len(set(names)), "工具名重复会让 tools/list 有两条同名工具")
        for name in ("canvas_state", "node_create", "flow_create", "link_nodes", "node_generate"):
            self.assertIn(name, names)

    def test_read_only_hides_live_write_tools(self):
        rows = {row["name"] for row in self.mcp.tool_rows(read_only=True)}
        self.assertIn("canvas_state", rows)
        self.assertNotIn("node_create", rows)
        self.assertNotIn("link_nodes", rows)

    def test_write_mode_lists_live_write_tools(self):
        rows = {row["name"] for row in self.mcp.tool_rows(read_only=False)}
        self.assertIn("node_create", rows)
        self.assertIn("flow_create", rows)


class HttpTests(unittest.TestCase):
    """HTTP 门面：401 / 200 + ok:false 的分工。"""

    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient

        from app import main

        cls.client = TestClient(main.app, base_url="http://127.0.0.1")

    def setUp(self):
        detach_all()

    def test_status(self):
        res = self.client.get("/api/live/status")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertTrue(body["ok"])
        self.assertGreaterEqual(body["tools"], 15)
        self.assertTrue(body["token_required"])

    def test_tool_requires_token(self):
        res = self.client.post("/api/live/tool", json={"name": "canvas_state"})
        self.assertEqual(res.status_code, 401)
        self.assertIn("令牌", res.json()["error"])

    def test_tool_without_page_returns_reason(self):
        res = self.client.post("/api/live/tool", json={"name": "node_create", "input": {"node_type": "prompt"}},
                               headers={"X-Live-Token": live_bridge.token()})
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertFalse(body["ok"])
        self.assertIn("没有已连接的画布页面", body["error"])

    def test_unknown_client_state_conflict(self):
        res = self.client.post("/api/live/state", params={"client_id": "ghost"}, json={})
        self.assertEqual(res.status_code, 409)

    def test_ping_marks_page_alive(self):
        client_id, _box = live_bridge.attach()
        with live_bridge._LOCK:
            live_bridge._CLIENTS[client_id].seen = time.time() - 300
        res = self.client.post("/api/live/ping", params={"client_id": client_id})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["alive"])
        self.assertTrue(self.client.get("/api/live/status").json()["has_canvas"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
