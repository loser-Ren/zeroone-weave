# -*- coding: utf-8 -*-
"""能力契约层（动作 ops / 角色 roles / 目录型号规范化）的用例。

为什么单独一个文件：这一层是「填了能力却不生效」的高发区——写入白名单、
两处 capabilities 重建、目录型号名带空格，任何一个漏掉都会让界面看起来在跑、
实际什么都没落盘。全是纯函数与存储层用例，不联网、不起服务，不到一秒跑完。

运行：
  python tests/test_capability.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 与 test_provider_platform 同口径：数据目录必须在 import app 之前指到临时目录
if not os.environ.get("SIMPLE_DATA_DIR"):
    _TEMP_ROOT = Path(tempfile.mkdtemp(prefix="capability_test_"))
    os.environ["SIMPLE_HOME"] = ""
    os.environ["SIMPLE_DATA_DIR"] = str(_TEMP_ROOT / "data")
    os.environ["SIMPLE_CANVAS_DIR"] = str(_TEMP_ROOT / "data" / "canvases")
    os.environ["SIMPLE_ASSET_DIR"] = str(_TEMP_ROOT / "assets")
    os.environ["SIMPLE_LOG_DIR"] = str(_TEMP_ROOT / "logs")

from app import capability, config, external_api, gen_catalog  # noqa: E402
from app import ops as ops_def, provider_store  # noqa: E402

# 中转站真实目录里的五个型号（截图 2026-11-16 09:11）：两个带空格、两个带中文
CATALOG_NAMES = [
    "Image 2",
    "Image 2.5 Sunburst",
    "Image 2.6 Sunburst",
    "Image-2.5-Sunburst-原生API",
    "Image-2.6-Sunburst-原生API",
]


def _wipe() -> None:
    for file in (provider_store.path(), config.EXTERNAL_MODELS_FILE):
        if file.is_file():
            file.unlink()


class OpsDefTest(unittest.TestCase):
    def test_normalize_filters_and_dedupes(self):
        got = ops_def.normalize(["image.t2i", "IMAGE.T2I", "nope", "", "video.i2v"])
        self.assertEqual(got, ["image.t2i", "video.i2v"])

    def test_normalize_accepts_comma_string(self):
        self.assertEqual(ops_def.normalize("image.t2i, image.edit"), ["image.t2i", "image.edit"])

    def test_unknown_is_reported_not_silently_dropped(self):
        self.assertEqual(ops_def.unknown(["image.t2i", "image.t2i.upscale"]), ["image.t2i.upscale"])

    def test_derive_per_capability(self):
        self.assertEqual(ops_def.derive("image"), ["image.t2i"])
        self.assertEqual(ops_def.derive("video"), ["video.t2v"])
        self.assertEqual(ops_def.derive("audio"), ["audio.tts"])
        self.assertEqual(ops_def.derive("text"), ["text.chat"])
        self.assertEqual(ops_def.derive("multimodal"), ["image.t2i", "text.chat"])

    def test_derive_video_uses_purpose(self):
        self.assertEqual(ops_def.derive("video", "i2v"), ["video.i2v"])
        self.assertEqual(ops_def.derive("video", "lipsync"), ["video.i2v"])

    def test_derive_adds_flf2v_only_with_last_frame(self):
        self.assertIn("video.flf2v", ops_def.derive("video", "t2v", has_last_frame=True))
        self.assertNotIn("video.flf2v", ops_def.derive("video", "t2v"))

    def test_capability_of_mixed_ops(self):
        self.assertEqual(ops_def.capability_of(["image.t2i", "image.edit"]), "image")
        self.assertEqual(ops_def.capability_of(["image.t2i", "text.chat"]), "multimodal")
        self.assertEqual(ops_def.capability_of([]), "")


class OpsOfTest(unittest.TestCase):
    def test_declared_wins_over_capability(self):
        row = {"capability": "text", "capabilities": {"ops": ["image.t2i"]}}
        info = capability.ops_of(row)
        self.assertEqual(info["ops"], ["image.t2i"])
        self.assertTrue(info["declared"])

    def test_derived_is_marked(self):
        info = capability.ops_of({"capability": "audio"})
        self.assertEqual(info["ops"], ["audio.tts"])
        self.assertFalse(info["declared"])

    def test_image_with_ref_slot_also_gets_edit(self):
        row = {"capability": "image", "inputs": {"images": {"max": 2}}}
        self.assertIn("image.edit", capability.ops_of(row)["ops"])

    def test_unknown_declaration_still_visible(self):
        row = {"capability": "image", "capabilities": {"ops": ["image.t2i", "image.upscale"]}}
        info = capability.ops_of(row)
        self.assertEqual(info["ops"], ["image.t2i"])
        self.assertEqual(info["unknown"], ["image.upscale"])

    def test_empty_row_gives_empty_ops(self):
        self.assertEqual(capability.ops_of({})["ops"], [])


class SlugTest(unittest.TestCase):
    def test_real_catalog_names_become_legal_ids(self):
        got = [capability.slug(name) for name in CATALOG_NAMES]
        self.assertEqual(got, [
            "image-2", "image-2.5-sunburst", "image-2.6-sunburst",
            "image-2.5-sunburst-native-api", "image-2.6-sunburst-native-api",
        ])
        for one in got:
            self.assertRegex(one, provider_store.ID_RE)

    def test_unique_suffix_on_collision(self):
        self.assertEqual(capability.unique_slug("Flux Dev", ["flux-dev"]), "flux-dev-2")
        self.assertEqual(capability.unique_slug("Flux Dev", ["flux-dev", "flux-dev-2"]), "flux-dev-3")

    def test_name_beats_policy_group(self):
        # a2afans 是 openai-compatible（分组=对话），但目录里卖图片模型：
        # 用分组覆盖名字会把 Image 2.5 判成对话，这是适配时踩到的第一个坑。
        self.assertEqual(capability.guess_capability("Image 2.5 Sunburst", group="对话"), "image")

    def test_group_is_fallback_only(self):
        self.assertEqual(capability.guess_capability("mystery-model", group="对话"), "text")
        self.assertEqual(capability.guess_capability("mystery-model"), "image")

    def test_declared_domains_beat_policy_group(self):
        """连接声明的领域比策略分组更具体（2026-11-26）。

        建的是「只出图」的连接，目录里出现 `Demo Gamma` / `m1` 这种没有语义的名字，
        按策略分组（openai-compatible 是「对话」）兜成 text，模型就全跑进 AI 助手组了。
        """
        self.assertEqual(
            capability.guess_capability("Demo Gamma", group="对话", domains=["image"]), "image")
        self.assertEqual(
            capability.guess_capability("m1", group="对话", domains=["video"]), "video")
        # 声明里带 text（或跨多个领域）就仍按分组走——不猜
        self.assertEqual(
            capability.guess_capability("m1", group="对话", domains=["text", "image"]), "text")
        # 名字永远优先于声明
        self.assertEqual(
            capability.guess_capability("Image 2.5", group="对话", domains=["text"]), "image")
        # 不传 domains 时行为不变（老调用方）
        self.assertEqual(capability.guess_capability("m1", group="对话"), "text")

    def test_guesses_by_word(self):
        self.assertEqual(capability.guess_capability("seedance-2.5"), "video")
        self.assertEqual(capability.guess_capability("speech-2.6"), "audio")
        self.assertEqual(capability.guess_capability("deepseek-v3.2"), "text")
        self.assertEqual(capability.guess_capability("gpt-4o-image"), "image")


class AdoptPlanTest(unittest.TestCase):
    def test_plan_marks_existing(self):
        plan = capability.adopt_plan(CATALOG_NAMES, ["image-2"], provider="p")
        self.assertTrue(plan[0]["exists"])
        self.assertFalse(plan[1]["exists"])

    def test_plan_actions_are_declared_as_derived(self):
        plan = capability.adopt_plan(["Image 2"], [], provider="p")
        self.assertEqual(plan[0]["capabilities"]["ops"], ["image.t2i"])
        self.assertFalse(plan[0]["capabilities"]["declared"])

    def test_duplicate_names_in_one_plan_do_not_collide(self):
        plan = capability.adopt_plan(["Flux Dev", "flux-dev"], [], provider="p")
        self.assertEqual([row["id"] for row in plan], ["flux-dev", "flux-dev-2"])


class CheckTest(unittest.TestCase):
    def test_missing_required_role(self):
        problems = capability.check("image.edit", {}, {})
        self.assertEqual(problems[0]["code"], "ref_slot_invalid")

    def test_unsupported_op(self):
        problems = capability.check("video.flf2v", {}, {"ops": ["image.t2i"]})
        self.assertEqual(problems[0]["code"], "unsupported_op")

    def test_too_many_images(self):
        refs = {"source": "a.png", "style": "b.png", "subject": "c.png"}
        problems = capability.check("image.edit", refs, {"maxImageReferences": 2})
        self.assertEqual([p["code"] for p in problems], ["ref_too_many"])

    def test_ok_case_is_silent(self):
        self.assertEqual(capability.check("image.t2i", {}, {"ops": ["image.t2i"]}), [])


class StoreTest(unittest.TestCase):
    def setUp(self):
        _wipe()
        provider_store.upsert_provider({"id": "a2afans", "label": "A2A", "base": "https://x.example",
                                        "policy_id": "openai-compatible", "auth": {"mode": "none"}})

    def tearDown(self):
        _wipe()

    def test_upsert_keeps_capabilities(self):
        # 回归：以前 upsert_model 用白名单构造记录，capabilities 根本存不下来
        provider_store.upsert_model({
            "provider": "a2afans", "name": "Image-2.5-Sunburst", "capability": "image",
            "capabilities": {"ops": ["image.t2i", "image.edit"], "limits": {"durations": [5]}},
        })
        row = provider_store.model_of("a2afans/image-2.5-sunburst")
        self.assertEqual(row["capabilities"]["ops"], ["image.t2i", "image.edit"])
        self.assertEqual(row["capabilities"]["limits"], {"durations": [5]})

    def test_capability_derived_from_declared_ops(self):
        provider_store.upsert_model({
            "provider": "a2afans", "name": "seedance", "capabilities": {"ops": ["video.t2v"]},
        })
        self.assertEqual(provider_store.model_of("a2afans/seedance")["capability"], "video")

    def test_gen_models_keeps_declared_caps(self):
        provider_store.upsert_model({
            "provider": "a2afans", "name": "nano", "capability": "image",
            "capabilities": {"ops": ["image.t2i", "image.edit"],
                             "roles": {"images": ["source"]}},
        })
        row = [item for item in provider_store.gen_models() if item["id"] == "a2afans/nano"][0]
        self.assertEqual(row["capabilities"]["ops"], ["image.t2i", "image.edit"])
        self.assertEqual(row["ops"], ["image.t2i", "image.edit"])
        self.assertTrue(row["ops_declared"])
        self.assertTrue(row["capabilities"]["protocol_v2"])

    def test_summary_exposes_ops(self):
        provider_store.upsert_model({"provider": "a2afans", "name": "flux", "capability": "image"})
        row = provider_store.summary()["models"][0]
        self.assertEqual(row["ops"], ["image.t2i"])
        self.assertFalse(row["ops_declared"])

    def test_external_models_keeps_declared_caps(self):
        config.EXTERNAL_MODELS_FILE.parent.mkdir(parents=True, exist_ok=True)
        config.EXTERNAL_MODELS_FILE.write_text(
            '{"providers": [], "models": [{"id": "foo/t2i", "provider": "foo",'
            ' "capability": "image", "endpoint": "/v1/images",'
            ' "capabilities": {"ops": ["image.t2i", "image.edit"]}}]}', encoding="utf-8")
        row = external_api.models()[0]
        self.assertEqual(row["capabilities"]["ops"], ["image.t2i", "image.edit"])
        self.assertEqual(row["ops"], ["image.t2i", "image.edit"])


class CatalogAttachTest(unittest.TestCase):
    def test_enrich_attaches_derived_ops(self):
        row = gen_catalog.enrich({"id": "custom/x", "provider": "comfy-local", "kind": "image",
                                  "label": "X", "params": {}})
        self.assertEqual(row["ops"], ["image.t2i"])
        self.assertFalse(row["ops_declared"])

    def test_declared_ops_override_capability(self):
        row = gen_catalog.enrich({"id": "a2/x", "provider": "a2afans", "kind": "image",
                                  "capability": "text", "params": {},
                                  "capabilities": {"external": True, "ops": ["image.t2i"]}})
        self.assertEqual(row["capability"], "image")
        self.assertTrue(row["ops_declared"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
