# -*- coding: utf-8 -*-
"""内置 ComfyUI 能力画像（workflows/_spec/capability_profiles.json）的用例。

为什么单独一个文件：这一层决定「画布/应用页说这个模型能干什么」，错了不会报错，
只会安静地少一个槽或错一个动作。全是对着真实工作流契约跑的纯函数用例，不起服务。

运行：
  python tests/test_capability_profile.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if not os.environ.get("SIMPLE_DATA_DIR"):
    _TEMP_ROOT = Path(tempfile.mkdtemp(prefix="cap_profile_test_"))
    os.environ["SIMPLE_HOME"] = ""
    os.environ["SIMPLE_DATA_DIR"] = str(_TEMP_ROOT / "data")
    os.environ["SIMPLE_CANVAS_DIR"] = str(_TEMP_ROOT / "data" / "canvases")
    os.environ["SIMPLE_ASSET_DIR"] = str(_TEMP_ROOT / "assets")
    os.environ["SIMPLE_LOG_DIR"] = str(_TEMP_ROOT / "logs")

from app import capability_profile as cp  # noqa: E402
from app import gen_catalog  # noqa: E402
from app import ops as ops_def  # noqa: E402


def _row(workflow: str, capability: str = "image", **extra) -> dict:
    row = {"id": "custom/probe", "provider": "comfy-local", "workflow": workflow,
           "capability": capability, "label": "探针"}
    row.update(extra)
    return row


class SpecTest(unittest.TestCase):

    def test_spec_loads_clean(self):
        data = cp.catalog()
        self.assertEqual(data["errors"], [])
        self.assertIn("comfy-local", data["applies_to"])
        self.assertTrue(data["profiles"])
        for item in data["profiles"]:
            self.assertTrue(item["ops"], f"画像 {item['id']} 没有动作，等于没写")
            for op in item["ops"]:
                self.assertIn(op, ops_def.OPS)

    def test_profiles_have_verified_date(self):
        """画像要么写核对日期，要么别进表——与 model_protocol.presets() 同口径。"""
        for item in cp.catalog()["profiles"]:
            self.assertTrue(item["verified"], f"画像 {item['id']} 缺 verified 日期")


class MatchTest(unittest.TestCase):

    def test_match_by_workflow_stem(self):
        profile = cp.resolve(_row("imported/krea2.json"))
        self.assertIsNotNone(profile)
        self.assertEqual(profile["id"], "krea2")

    def test_match_is_case_insensitive(self):
        profile = cp.resolve(_row("imported/Krea2-高清生图.json"))
        self.assertEqual((profile or {}).get("id"), "krea2")

    def test_explicit_profile_wins(self):
        profile = cp.resolve(_row("imported/不认识的工作流.json", capability_profile="h3"))
        self.assertEqual((profile or {}).get("id"), "h3")

    def test_unknown_workflow_has_no_profile(self):
        self.assertIsNone(cp.resolve(_row("imported/随便一个.json")))

    def test_other_provider_untouched(self):
        row = _row("imported/krea2.json")
        row["provider"] = "a2afans-gpt2"
        self.assertIsNone(cp.apply(row))
        self.assertNotIn("capabilities", row)


class ApplyTest(unittest.TestCase):

    def test_krea2_gets_profile_ops(self):
        row = _row("imported/krea2.json")
        info = cp.apply(row)
        self.assertEqual(info["source"], "profile")
        self.assertEqual(row["ops"] if "ops" in row else row["capabilities"]["ops"], ["image.t2i"])
        self.assertEqual(row["capabilities"]["ops_source"], "profile")
        # 契约里没有素材变量 → 明确写 0，前端才能拒绝挂参考图而不是提交后失败
        self.assertEqual(row["capabilities"]["limits"]["maxImageReferences"], 0)

    def test_h3_roles_come_from_contract(self):
        """H3 没有首尾帧槽，参考图是 subject（参考主体），不能冒充图生视频。"""
        row = _row("imported/h3.json", "video")
        info = cp.apply(row)
        self.assertEqual(info["ops"], ["video.t2v"])
        roles = row["capabilities"]["roles"]
        self.assertEqual(roles["subject"], ["ref_image_1", "ref_image_2", "ref_image_3"])
        self.assertEqual(roles["video"], ["ref_video_1", "ref_video_2", "ref_video_3"])
        self.assertNotIn("first_frame", roles)
        self.assertEqual(row["capabilities"]["limits"]["maxVideoReferences"], 3)

    def test_contract_only_workflow_gets_contract_source(self):
        """没登记画像但契约里有 9 个参考图槽：按契约推断，且不吞掉槽数量。"""
        row = _row("imported/qa-fullflow-mv.json", "video")
        info = cp.apply(row)
        self.assertEqual(info["source"], "contract")
        self.assertEqual(info["ops"], ["video.t2v"])
        self.assertEqual(len(row["capabilities"]["roles"]["subject"]), 9)

    def test_user_declared_ops_win(self):
        row = _row("imported/krea2.json")
        row["capabilities"] = {"ops": ["image.edit"]}
        info = cp.apply(row)
        self.assertEqual(info["source"], "user")
        self.assertEqual(row["capabilities"]["ops"], ["image.edit"])

    def test_missing_workflow_changes_nothing(self):
        """契约读不出来时这一层不表态：不写 maxImageReferences=0，也不冒充「按契约推断」。

        那条 0 会把本来能挂图的工作流在预检里判死；假来源会让排查从错误的方向开始。
        """
        row = _row("imported/并不存在.json")
        self.assertIsNone(cp.apply(row))
        self.assertNotIn("capabilities", row)


class RoleMergeTest(unittest.TestCase):

    def test_empty_override_disables_role(self):
        merged = cp._merge_roles({"subject": ["ref_image_1"], "first_frame": ["first_frame"]},
                                 {"subject": []})
        self.assertNotIn("subject", merged)
        self.assertIn("first_frame", merged)

    def test_string_override_replaces(self):
        merged = cp._merge_roles({"subject": ["ref_image_1"]}, {"subject": "first_frame"})
        self.assertEqual(merged["subject"], ["first_frame"])


class FallbackTest(unittest.TestCase):

    def test_image_with_source_is_edit(self):
        self.assertEqual(cp.fallback_ops("image", {"source": ["input_image"]}), ["image.edit"])

    def test_video_last_frame_is_flf2v(self):
        self.assertEqual(
            cp.fallback_ops("video", {"first_frame": ["a"], "last_frame": ["b"]}),
            ["video.flf2v"])

    def test_video_first_frame_is_i2v(self):
        self.assertEqual(cp.fallback_ops("video", {"first_frame": ["a"]}), ["video.i2v"])

    def test_video_no_media_is_t2v(self):
        self.assertEqual(cp.fallback_ops("video", {}), ["video.t2v"])

    def test_other_kinds(self):
        self.assertEqual(cp.fallback_ops("audio", {}), ["audio.tts"])
        self.assertEqual(cp.fallback_ops("text", {}), ["text.chat"])
        self.assertEqual(cp.fallback_ops("unknown-kind", {}), [])


class CatalogWireTest(unittest.TestCase):

    def test_enrich_adds_labels_and_source(self):
        """enrich 是唯一出口：动作中文名和来源都要在这里补齐，前端才不用抄表。"""
        row = gen_catalog.enrich(_row("imported/krea2.json", label="Krea2-高清生图"))
        self.assertEqual(row["ops"], ["image.t2i"])
        self.assertEqual(row["ops_label"], ["文生图"])
        self.assertEqual(row["ops_source"], "profile")
        self.assertEqual(row["capability_profile"], "krea2")

    def test_h3_role_labels_localized(self):
        row = gen_catalog.enrich(_row("imported/h3.json", "video"))
        self.assertEqual(row["role_labels"]["subject"], "参考主体")
        self.assertEqual(row["role_labels"]["video"], "参考视频")


if __name__ == "__main__":
    unittest.main(verbosity=2)
