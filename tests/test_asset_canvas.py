# -*- coding: utf-8 -*-
"""资产上画布接口：提示词要不要跟过去、落点会不会叠在老节点上。

只 patch 存储层，不碰真实 data/canvases —— 这里验的是「一条资产该变成几个节点」。
"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import routes_assets


class AssetToCanvasTest(unittest.TestCase):
    def setUp(self):
        self.canvas = {"id": "c1", "nodes": [
            {"id": "n1", "x": 100, "y": 60, "w": 332, "h": 220},
        ]}
        self.appended: list = []
        self.asset = {"id": "a1", "url": "/assets/a.png", "kind": "image",
                      "name": "窗边侧光", "prompt": "一位二十七岁的女性侧脸"}
        self.patches = [
            patch.object(routes_assets.assets, "get_asset", lambda aid: self.asset),
            patch.object(routes_assets.canvas_store, "load_canvas", lambda cid: self.canvas),
            patch.object(routes_assets.canvas_store, "append_node", self._append),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in self.patches:
            patcher.stop()

    def _append(self, canvas_id, node):
        self.appended.append(node)
        self.canvas["nodes"].append(node)
        return self.canvas

    def test_default_carries_prompt(self):
        out = routes_assets.asset_to_canvas("a1", {"canvas_id": "c1"})
        self.assertTrue(out["with_prompt"])
        # 提示词与参考图在同一个生成节点里，不再拆成 prompt 卡 + 素材卡
        self.assertEqual(len(out["nodes"]), 1)
        node = out["nodes"][0]
        self.assertEqual(node["type"], "image")
        self.assertEqual(node["nodeKind"], "gen")
        self.assertEqual(node["prompt"], self.asset["prompt"])
        self.assertEqual(node["images"][0]["url"], self.asset["url"])
        # 素材节点带上资产 id，画布节点与库里这条记录才对得起来
        self.assertEqual(node["images"][0]["assetId"], "a1")

    def test_lands_right_of_existing_nodes(self):
        routes_assets.asset_to_canvas("a1", {"canvas_id": "c1"})
        node = self.appended[0]
        # 老节点右边 432（100 + 332），再空 80
        self.assertEqual(node["x"], 512)
        self.assertEqual(node["y"], 60)

    def test_with_prompt_off(self):
        out = routes_assets.asset_to_canvas("a1", {"canvas_id": "c1", "with_prompt": False})
        self.assertFalse(out["with_prompt"])
        self.assertEqual([n["type"] for n in out["nodes"]], ["output"])

    def test_asset_without_prompt_never_adds_prompt_node(self):
        self.asset = dict(self.asset, prompt="")
        out = routes_assets.asset_to_canvas("a1", {"canvas_id": "c1"})
        self.assertFalse(out["with_prompt"])
        self.assertEqual(len(out["nodes"]), 1)
        self.assertEqual(out["nodes"][0]["type"], "output")

    def test_video_asset_with_prompt_becomes_video_gen_node(self):
        self.asset = dict(self.asset, kind="video", url="/assets/a.mp4")
        out = routes_assets.asset_to_canvas("a1", {"canvas_id": "c1"})
        node = out["nodes"][0]
        self.assertEqual(len(out["nodes"]), 1)
        self.assertEqual(node["type"], "minimax")
        self.assertEqual(node["nodeKind"], "gen")
        seg = node["segments"][0]
        self.assertEqual(seg["prompt"], self.asset["prompt"])
        self.assertEqual(seg["refs"][0]["url"], "/assets/a.mp4")
        self.assertEqual(node["materials"][0]["url"], "/assets/a.mp4")
        self.assertEqual(node["selectedSegmentId"], seg["id"])

    def test_gen_node_never_marked_as_asset(self):
        """nodeKind=asset 会让 isAssetCard() 藏掉输入框，生成节点必须写 gen。"""
        out = routes_assets.asset_to_canvas("a1", {"canvas_id": "c1"})
        self.assertEqual(out["nodes"][0].get("nodeKind"), "gen")


if __name__ == "__main__":
    unittest.main()
