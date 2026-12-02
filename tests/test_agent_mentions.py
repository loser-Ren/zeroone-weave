# -*- coding: utf-8 -*-
"""聊天框 `@` 引用清单（app/agent_mentions.py）。

这一层不搬数据，只做「用户点了谁」到「模型读得懂的指代」的翻译：正文里只有
`@首帧参考图` 这样的名字，工具参数要的却是 node_id。名字会重名、会被自动命名成
`图 1`，所以 id 必须由前端显式带上，而带上来的东西是**不可信输入**（第三方面板、
手改的请求体）：要防换行把清单结构顶乱、防重复 id 灌满上下文、防未知 kind 混进
工具参数。每一条都钉一个用例。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if not os.environ.get("SIMPLE_HOME"):
    os.environ["SIMPLE_HOME"] = tempfile.mkdtemp(prefix="libtvs-mentions-")

from app import agent_mentions as am  # noqa: E402


class MentionDigestTests(unittest.TestCase):
    def test_empty_and_garbage(self):
        for bad in (None, [], "x", {}, [None, 1, "node"], [{"kind": "node"}]):
            self.assertEqual(am.digest(bad), "", f"{bad!r} 不该生成清单")

    def test_node_and_asset_lines(self):
        text = am.digest([
            {"kind": "node", "id": "node_ab12", "type": "image", "name": "首帧参考图",
             "xy": "120,340", "prompt": "红衣背影"},
            {"kind": "asset", "id": "asset_9f8", "assetKind": "image",
             "name": "街景.png", "url": "/assets/img/x.png"},
        ])
        self.assertTrue(text.startswith(am.HEADER))
        self.assertIn("- 节点 node_ab12 [image]「首帧参考图」 坐标(120,340) 提示词：红衣背影", text)
        self.assertIn("- 素材 asset_9f8（image）街景.png 地址：/assets/img/x.png", text)

    def test_matches_frontend_copy(self):
        """与 static/js/global-agent.js 的 mentionSummary() 逐字一致（探针那边同款样例）。"""
        text = am.digest([
            {"kind": "node", "id": "node_ab12", "name": "首帧参考图", "type": "image",
             "xy": "120,340", "prompt": "红衣背影，\n 街景"},
            {"kind": "asset", "id": "asset_9f8", "name": "街景.png",
             "assetKind": "image", "url": "/assets/img/x.png"},
        ])
        expected = "\n".join([
            "【用户 @ 点名的对象】（工具参数里的 node_id / asset_id 直接用这里的 id，不要猜）",
            "- 节点 node_ab12 [image]「首帧参考图」 坐标(120,340) 提示词：红衣背影， 街景",
            "- 素材 asset_9f8（image）街景.png 地址：/assets/img/x.png",
        ])
        self.assertEqual(text, expected)

    def test_newlines_cannot_break_structure(self):
        text = am.digest([{"kind": "node", "id": "n1", "type": "image",
                           "name": "坏\n名字", "prompt": "第一行\n第二行"}])
        body = text.split("\n")
        self.assertEqual(len(body), 2, "一条引用只许占一行")
        self.assertIn("坏 名字", body[1])
        self.assertIn("提示词：第一行 第二行", body[1])

    def test_duplicate_id_collapses(self):
        text = am.digest([
            {"kind": "node", "id": "n1", "name": "A"},
            {"kind": "node", "id": "n1", "name": "A 第二次"},
            {"kind": "asset", "id": "n1", "name": "同名但不是同一类"},
        ])
        self.assertEqual(text.count("- 节点 n1"), 1)
        self.assertEqual(text.count("- 素材 n1"), 1, "kind 不同就是不同对象")

    def test_unknown_kind_skipped(self):
        text = am.digest([{"kind": "canvas", "id": "c1"}, {"kind": "node", "id": "n1", "name": "A"}])
        self.assertNotIn("c1", text)
        self.assertIn("n1", text)

    def test_caps(self):
        rows = [{"kind": "node", "id": f"n{i}", "name": "节点" * 200, "prompt": "长" * 500}
                for i in range(40)]
        text = am.digest(rows)
        self.assertEqual(text.count("- 节点 "), am.MAX_REFS)
        self.assertNotIn("长" * (am.MAX_PROMPT + 1), text)
        self.assertNotIn("节点" * 40, text, "名字要截断")


if __name__ == "__main__":
    unittest.main()
