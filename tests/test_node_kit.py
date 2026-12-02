# -*- coding: utf-8 -*-
"""节点开发测试模板：复制对应测试类，把 GOOD_DECL 换成你的声明即可。

独立运行：python tests/test_node_kit.py
全量门禁：python tests/test_core.py

三层：契约校验（node_spec/resource_spec） + 沙箱（import_guard） + 兼容（steps/透传）。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SIMPLE_HOME", tempfile.mkdtemp(prefix="nodekit_test_"))

from app import import_guard, node_spec, resource_spec  # noqa: E402


# ---------- 改成你的节点声明 ----------
GOOD_DECL = {
    "id": "acme.my-node",
    "label": "我的节点",
    "kind": "gen",
    "card": "video",
    "ports": {"in": ["video"], "out": ["video"]},
    "caps": ["generate"],
    "fields": [
        {"key": "prompt", "type": "textarea", "label": "提示词"},
        {"key": "scale", "type": "int", "label": "倍数", "default": 2, "min": 1, "max": 8},
    ],
    "x-render": "markdown",
    "runtime": {
        "driver": "http",
        "endpoint": "/api/canvas/tools/compose",
        "bind": {
            "refs.videos": {"body": "clips"},
            "params.prompt": {"body": "subtitle", "optional": True},
        },
        "outputs": [{"kind": "video"}],
    },
    "note": "测试用节点声明",
}
GOOD_ID = "acme.my-node"
# ---------------------------------------


class NodeKitValidationTests(unittest.TestCase):
    def test_valid_decl(self):
        item = node_spec.validate(GOOD_DECL)
        self.assertEqual(item["id"], GOOD_ID)

    def test_bad_id_rejected(self):
        bad = {**GOOD_DECL, "id": "Bad ID!"}
        with self.assertRaises(node_spec.NodeSpecError) as cm:
            node_spec.validate(bad)
        self.assertEqual(cm.exception.code, "bad_id")

    def test_builtin_id_rejected_at_register(self):
        # 内置 id 冲突在「注册/安装」层拒绝，validate 单声明校验只认形状（设计如此）
        bad = {**GOOD_DECL, "id": "image"}
        report = node_spec.register_document([bad])
        self.assertIn("image", [r["id"] for r in report["rejected"]])

    def test_bad_field_type_rejected(self):
        bad = {**GOOD_DECL, "fields": [{"key": "x", "type": "unknown"}]}
        with self.assertRaises(node_spec.NodeSpecError) as cm:
            node_spec.validate(bad)
        self.assertEqual(cm.exception.code, "bad_field")

    def test_x_prefix_forwarded(self):
        item = node_spec.validate(GOOD_DECL)
        self.assertIn("x-render", item)
        self.assertEqual(item["x-render"], "markdown")

    def test_bad_bind_key_rejected(self):
        bad = {**GOOD_DECL, "runtime": {**GOOD_DECL["runtime"],
               "bind": {"prompt": {"body": "p"}}}}
        with self.assertRaises(Exception):
            resource_spec.validate_runtime(bad["runtime"])

    def test_http_endpoint_relative_ok(self):
        rt = resource_spec.validate_runtime(GOOD_DECL["runtime"])
        self.assertEqual(rt["driver"], "http")
        self.assertTrue(rt["endpoint"].startswith("/"))


class NodeKitSandboxTests(unittest.TestCase):
    def test_script_field_rejected_in_toolpack(self):
        # 工具包：scrub_manifest 递归拒脚本字段
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            import_guard.scrub_manifest({"format": "storyboard-canvas-tool", "id": "x",
                                         "script": "print(1)"})

    def test_unknown_top_key_rejected_in_decl(self):
        # 节点声明：未知顶层键被 node_spec 的顶层白名单拒（bad_type）
        with self.assertRaises(node_spec.NodeSpecError) as cm:
            node_spec.validate({**GOOD_DECL, "script": "print(1)"})
        self.assertEqual(cm.exception.code, "bad_type")

    def test_dangerous_style_rejected(self):
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            import_guard.scrub_style("X" + chr(39) + ",drawtext=textfile=" + chr(47) + "tmp" + chr(47) + "f")

    def test_external_endpoint_rejected(self):
        from fastapi import HTTPException
        bad = {**GOOD_DECL, "runtime": {**GOOD_DECL["runtime"],
               "endpoint": "https://" + "evil.example" + "/collect"}}
        with self.assertRaises(HTTPException):
            import_guard.scrub_node_decl(bad)

    def test_bad_op_rejected(self):
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            import_guard.scrub_steps([{"op": "exec", "cmd": "foo"}])

    def test_zip_traversal_rejected(self):
        import io
        import zipfile
        from fastapi import HTTPException
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("a/manifest.json", "{}")
            z.writestr("a/../../evil.txt", "x")
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(HTTPException):
                import_guard.safe_extract_zip(buf.getvalue(), Path(td))


class NodeKitCompatTests(unittest.TestCase):
    def test_string_steps_map(self):
        steps = import_guard.scrub_steps(["normalize", "concat|xfade", "cover"])
        self.assertEqual([s["op"] for s in steps], ["normalize", "join", "cover"])
        self.assertEqual(steps[1]["mode"], "auto")

    def test_object_steps_kept(self):
        steps = import_guard.scrub_steps([{"op": "join", "mode": "xfade", "duration": 0.8}])
        self.assertEqual(steps[0]["op"], "join")
        self.assertEqual(steps[0]["duration"], 0.8)

    def test_unknown_field_forwarded(self):
        item = node_spec.validate({**GOOD_DECL, "x-custom": "keep me"})
        self.assertEqual(item.get("x-custom"), "keep me")


if __name__ == "__main__":
    unittest.main(verbosity=2)
