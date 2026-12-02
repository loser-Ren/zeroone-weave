# -*- coding: utf-8 -*-
"""机检契约：这份检查的价值全在「判得准」，所以测试用例挑的是真会崩片的写法。

为什么不测「WARN 数量」
----------------------
WARN 是建议，规则会随经验增加；把条数写进断言，每加一条规则就要改一次测试，
改着改着就有人直接把期望值调大——那这条测试就再也拦不住回归。
这里只钉两类：**该 FAIL 的必须 FAIL**（字段缺失、时间轴错、否定词、图槽越界），
**干净稿必须零 FAIL**（否则没人愿意用，因为怎么改都过不了）。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

CLEAN = """subject_definitions:
<Subject 1> is the woman in Picture 1.

summary:
A woman waits by a window while rain runs down the glass.

retention_analysis:
<Subject 1> fully_preserved.

detailed_description:
[Shot 1] A woman stands at the window; she holds a white cup in her right hand.
[Shot 2] At 00:03.000, the camera cuts to a close view of her face; she sets the cup on the sill.
[Shot 3] At 00:06.000, the camera holds still; she stays by the window for one second.

overall_soundscape:
Rain ticking on glass.

non_diegetic_music:
A single low cello note.
"""


class LintTextTests(unittest.TestCase):
    def test_clean_prompt_has_no_fail(self):
        from app import h3_lint
        out = h3_lint.lint_text(CLEAN, duration=10)
        self.assertTrue(out["ok"], [f"{r['code']} {r['msg']}" for r in out["fails"]])
        self.assertEqual(out["fails"], [])
        self.assertGreater(out["counts"]["PASS"], 0)

    def test_missing_fields_fail(self):
        from app import h3_lint
        out = h3_lint.lint_text("detailed_description:\n[Shot 1] A man stands.\n", duration=8)
        self.assertFalse(out["ok"])
        self.assertIn("H1", [r["code"] for r in out["fails"]])

    def test_first_shot_timestamp_fails(self):
        from app import h3_lint
        broken = CLEAN.replace("[Shot 1] A woman", "[Shot 1] At 00:00.000, a woman")
        out = h3_lint.lint_text(broken, duration=10)
        self.assertFalse(out["ok"])
        self.assertIn("H2", [r["code"] for r in out["fails"]])

    def test_shot_time_beyond_duration_fails(self):
        from app import h3_lint
        broken = CLEAN.replace("At 00:06.000", "At 00:12.000")
        out = h3_lint.lint_text(broken, duration=10)
        self.assertFalse(out["ok"])
        self.assertTrue(any("段时长" in r["msg"] for r in out["fails"]), out["fails"])

    def test_negative_words_in_body_fail(self):
        from app import h3_lint
        # 「不要」是词根污染：H3 会丢掉否定词，只把动词画出来
        broken = CLEAN.replace("she holds a white cup", "she does not move and holds a white cup")
        out = h3_lint.lint_text(broken, duration=10)
        self.assertFalse(out["ok"])
        self.assertTrue(any(r["code"].startswith("H13") for r in out["fails"]),
                        [r["code"] for r in out["fails"]])

    def test_empty_text_raises(self):
        from app import h3_lint
        with self.assertRaises(ValueError):
            h3_lint.lint_text("   ")

    def test_multi_segment_cross_slot_conflict(self):
        from app import h3_lint
        two = CLEAN + "\n\n" + CLEAN.replace(
            "<Subject 1> is the woman in Picture 1.",
            "<Subject 1> is the empty hall in Picture 1.")
        out = h3_lint.lint_text(two, duration=10)
        self.assertEqual(out["segments"], 2)
        self.assertTrue(any(r["code"] == "H34" for r in out["fails"]),
                        "同一 Picture 槽在两段里一为人一为景，必须判 FAIL")

    def test_whole_flag_keeps_single_segment(self):
        from app import h3_lint
        two = CLEAN + "\n\n" + CLEAN
        out = h3_lint.lint_text(two, duration=10, whole=True)
        self.assertEqual(out["segments"], 1)


class LintRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        from app.main import app
        cls.client = TestClient(app, base_url="http://127.0.0.1")

    def test_endpoint_returns_ok(self):
        r = self.client.post("/api/h3/lint", json={"text": CLEAN, "duration": 10})
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertTrue(data["ok"])
        self.assertIn("headline", data)

    def test_endpoint_rejects_empty(self):
        r = self.client.post("/api/h3/lint", json={"text": "  "})
        self.assertEqual(r.status_code, 400)

    def test_endpoint_rejects_unknown_aspect(self):
        r = self.client.post("/api/h3/lint", json={"text": CLEAN, "aspect": "7:3"})
        self.assertEqual(r.status_code, 400)

    def test_endpoint_rejects_out_of_range_duration(self):
        r = self.client.post("/api/h3/lint", json={"text": CLEAN, "duration": 40})
        self.assertEqual(r.status_code, 400)

    def test_endpoint_accepts_fullwidth_colon_aspect(self):
        r = self.client.post("/api/h3/lint", json={"text": CLEAN, "aspect": "9：16"})
        self.assertEqual(r.status_code, 200)


class ToolWiringTests(unittest.TestCase):
    def test_tool_registered_and_documented(self):
        from app import agent_protocol as proto
        from app.agent_store import TOOL_GROUPS
        self.assertIn("h3.lint", TOOL_GROUPS, "没登记就下不进协议，模型看不到这个工具")
        self.assertEqual(TOOL_GROUPS["h3.lint"], "read", "只读检查不该每次都要确认")
        self.assertIn("h3.lint", proto.LABELS)
        self.assertIn("h3.lint", proto.TOOL_ARGS)
        self.assertIn("h3.lint", proto.TOOL_USAGE)
        self.assertTrue(proto.is_canvas_tool("h3.lint"))

    def test_frontend_executor_has_branch(self):
        root = Path(__file__).resolve().parent.parent
        js = (root / "static/js/canvas-agent.js").read_text(encoding="utf-8")
        self.assertIn("case 'h3.lint'", js)
        self.assertIn("/h3/lint", js)
        ga = (root / "static/js/global-agent.js").read_text(encoding="utf-8")
        self.assertIn("h3.lint", ga, "全局助手也要能机检（不依赖画布）")
        self.assertIn("lintH3", ga)


class TemplateTests(unittest.TestCase):
    def test_new_templates_registered(self):
        from app import asset_templates as tpl
        ids = {row["id"] for row in tpl.list_templates()}
        for tid in ("six-view-character", "scene-sky", "scene-palace",
                    "scene-forest", "scene-room"):
            self.assertIn(tid, ids)

    def test_scene_card_renders_filled_prompt(self):
        from app import asset_templates as tpl
        out = tpl.render("scene-sky", {"场景描述": "铅黑色积雨云层叠"})
        self.assertIn("铅黑色积雨云层叠", out["prompt"])
        self.assertNotIn("{", out["prompt"], "占位符没替换干净")
        self.assertEqual(out["missing"], [])
        self.assertTrue(out["negative_prompt"])

    def test_scene_card_requires_description(self):
        from app import asset_templates as tpl
        out = tpl.render("scene-forest", {})
        self.assertIn("场景描述", out["missing"])

    def test_six_view_has_six_cells(self):
        from app import asset_templates as tpl
        out = tpl.render("six-view-character", {"人物描述": "齐肩黑发女性"})
        for token in ("正面胸像", "侧面胸像", "背面胸像",
                      "正面全身", "侧面全身", "背面全身"):
            self.assertIn(token, out["prompt"])
        self.assertEqual(out["params"]["aspect"], "2:3", "六视图是竖版 3×2，不能给横版")


class PipelineContextTests(unittest.TestCase):
    def test_context_carries_skill_body(self):
        from app import agent_pipelines as ap
        doc = ap.context_doc()
        self.assertIn("技能配方", doc, "只报技能名字，用户写的配方模型一个字都读不到")
        self.assertIn("节拍", doc, "分镜技能要带上节拍定镜头的算法")
        self.assertIn("h3.lint", doc, "配方里要明确要求出稿后自检")

    def test_context_caps_skill_body(self):
        from app import agent_pipelines as ap
        doc = ap.context_doc()
        self.assertLess(len(doc), 20000, "技能正文拼进系统提示要有限度")


if __name__ == "__main__":
    unittest.main()
