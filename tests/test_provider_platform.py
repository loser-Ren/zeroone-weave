# -*- coding: utf-8 -*-
"""厂商平台层（密钥 / 三张表 / 协议 v2 / HTTP 守卫）的用例。

为什么单独一个文件：这些模块是「配错就跑不通、跑不通还看不到原因」的地方，
必须能在不联网、不起服务的情况下把每条红线钉住。`test_core.py` 要起假 ComfyUI
和 TestClient，跑一轮十几秒；这里都是纯函数，跑完不到一秒，改协议逻辑时先跑这个。

运行：
  python tests/test_provider_platform.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 必须在 import app 之前把数据目录指到临时目录；若被 test_core 先 import 过，
# config 已经固定在那边的临时目录里（同样是临时目录），这里不覆盖，避免两份 config。
if not os.environ.get("SIMPLE_DATA_DIR"):
    _TEMP_ROOT = Path(tempfile.mkdtemp(prefix="provider_platform_test_"))
    os.environ["SIMPLE_HOME"] = ""
    os.environ["SIMPLE_DATA_DIR"] = str(_TEMP_ROOT / "data")
    os.environ["SIMPLE_CANVAS_DIR"] = str(_TEMP_ROOT / "data" / "canvases")
    os.environ["SIMPLE_ASSET_DIR"] = str(_TEMP_ROOT / "assets")
    os.environ["SIMPLE_LOG_DIR"] = str(_TEMP_ROOT / "logs")

from app import (agent_events, agent_store, agent_threads, config,  # noqa: E402
                 domains, http_guard, mcp_server, model_protocol, provider_policies,
                 provider_store, routes_provider_wizard as provider_wizard,
                 secrets_store, vendor_catalog)


# 假 Key 用拼接写：`open_source_check.py` 的 sk- 正则会按行扫字面量，
# 直接写一整串会被当成真凭据报 P0。运行时它仍然是一条完整的假 Key。
FAKE_KEY = "sk-" + "demo-secret-abcdef123456"


def _wipe() -> None:
    """每个用例从干净的目录开始：三张表 + 密钥 + 助手配置 + MCP 开关。"""
    for file in (provider_store.path(), agent_store.FILE, mcp_server.path(), agent_events.FILE):
        if file.is_file():
            file.unlink()
    secrets = config.DATA_DIR / "secrets"
    if secrets.is_dir():
        shutil.rmtree(secrets, ignore_errors=True)


class Base(unittest.TestCase):
    def setUp(self) -> None:
        config.ensure_dirs()
        _wipe()
        agent_store._MIGRATED[0] = False

    def tearDown(self) -> None:
        _wipe()
        agent_store._MIGRATED[0] = False


# --------------------------------------------------------------------- 密钥

class SecretStoreTests(Base):
    def test_save_read_remove(self):
        ref = secrets_store.save("prov_demo", "sk-abcdef123456")
        self.assertEqual(ref, "prov_demo")
        self.assertEqual(secrets_store.read(ref), "sk-abcdef123456")
        self.assertTrue(secrets_store.exists(ref))
        secrets_store.remove(ref)
        self.assertEqual(secrets_store.read(ref), "")
        self.assertFalse(secrets_store.exists(ref))

    def test_empty_value_clears(self):
        secrets_store.save("prov_demo", "abc")
        self.assertEqual(secrets_store.save("prov_demo", ""), "")
        self.assertFalse(secrets_store.exists("prov_demo"))

    def test_bad_ref_rejected(self):
        # 路径穿越必须被挡住：ref 会被拼成文件名
        for bad in ("../.env", "a/b", "..", ""):
            with self.assertRaises(secrets_store.SecretError):
                secrets_store.save(bad, "x")

    def test_hint_only_tail(self):
        self.assertEqual(secrets_store.hint_of("sk-1234567890"), "••••7890")
        self.assertEqual(secrets_store.hint_of("ab"), "••••")  # 太短的凭据一位都不显示
        self.assertEqual(secrets_store.hint_of(""), "")

    def test_env_wins_over_file(self):
        secrets_store.save("prov_demo", "from-file")
        os.environ["DEMO_PROVIDER_KEY"] = "from-env"
        try:
            self.assertEqual(secrets_store.resolve("DEMO_PROVIDER_KEY", "prov_demo"), "from-env")
            os.environ.pop("DEMO_PROVIDER_KEY")
            self.assertEqual(secrets_store.resolve("DEMO_PROVIDER_KEY", "prov_demo"), "from-file")
        finally:
            os.environ.pop("DEMO_PROVIDER_KEY", None)


# ------------------------------------------------------------------- 三张表

class ProviderStoreTests(Base):
    def test_provider_roundtrip(self):
        row = provider_store.upsert_provider({
            "id": "demo", "label": "演示云", "base": "https://api.demo.com/",
            "policy_id": "openai-compatible",
            "auth": {"mode": "header", "header": "Authorization", "prefix": "Bearer "},
        })
        self.assertEqual(row["id"], "demo")
        self.assertEqual(row["base"], "https://api.demo.com")  # 尾部斜杠被吃掉
        self.assertFalse(row["has_key"])
        provider_store.set_key("demo", "sk-demo-123456")
        self.assertTrue(provider_store.has_key("demo"))
        summary = provider_store.summary()
        self.assertEqual(summary["counts"]["providers"], 1)
        self.assertEqual(summary["counts"]["with_key"], 1)

    def test_bad_base_rejected(self):
        with self.assertRaises(provider_store.StoreError):
            provider_store.upsert_provider({"id": "x", "base": "api.demo.com"})

    def test_unknown_policy_rejected(self):
        with self.assertRaises(provider_store.StoreError):
            provider_store.upsert_provider({"id": "x", "base": "https://a.com",
                                            "policy_id": "nope"})

    def test_model_id_forced_prefix(self):
        provider_store.upsert_provider({"id": "demo", "base": "https://api.demo.com"})
        row = provider_store.upsert_model({"provider": "demo", "name": "t2i"})
        # 同名型号跨渠道不能共用 id，否则参数与计费会串台
        self.assertEqual(row["id"], "demo/t2i")
        row2 = provider_store.upsert_model({"provider": "demo", "id": "demo/t2i",
                                            "label": "改个名字"})
        self.assertEqual(row2["id"], "demo/t2i")
        self.assertEqual(len(provider_store.models()), 1)

    def test_model_requires_provider(self):
        with self.assertRaises(provider_store.StoreError):
            provider_store.upsert_model({"provider": "ghost", "name": "t2i"})

    def test_delete_provider_blocked_by_models(self):
        provider_store.upsert_provider({"id": "demo", "base": "https://api.demo.com"})
        provider_store.upsert_model({"provider": "demo", "name": "t2i"})
        with self.assertRaises(provider_store.StoreError):
            provider_store.remove_provider("demo")
        provider_store.remove_model("demo/t2i")
        provider_store.remove_provider("demo")
        self.assertEqual(provider_store.providers(), [])

    def test_key_never_in_summary(self):
        provider_store.upsert_provider({"id": "demo", "base": "https://api.demo.com"})
        provider_store.set_key("demo", FAKE_KEY)
        blob = json.dumps(provider_store.summary(), ensure_ascii=False)
        self.assertNotIn(FAKE_KEY, blob)
        self.assertIn("••••3456", blob)
        # 落盘的 json 里也不能有明文
        self.assertNotIn(FAKE_KEY, provider_store.path().read_text(encoding="utf-8"))

    def test_catalog_failure_must_warn(self):
        provider_store.upsert_provider({"id": "demo", "base": "https://api.demo.com",
                                        "policy_id": "media-async"})
        # 非 remote 的结果不许「静默成功」：必须带 warning，否则界面会当成已验证
        with self.assertRaises(provider_store.StoreError):
            provider_store.record_catalog("demo", ["demo/a"], source="static_unverified")
        result = provider_store.catalog_result("demo", fetched=None, error="网络不通")
        self.assertEqual(result["source"], "static_unverified")
        self.assertIn("未验证", result["warning"])
        ok = provider_store.catalog_result("demo", fetched=["demo/a", "demo/b"])
        self.assertEqual(ok["source"], "remote")
        self.assertEqual(len(ok["models"]), 2)

    def test_key_change_invalidates_catalog(self):
        provider_store.upsert_provider({"id": "demo", "base": "https://api.demo.com",
                                        "policy_id": "openai-compatible"})
        provider_store.record_catalog("demo", ["demo/a"], source="remote")
        self.assertTrue(provider_store.catalog_of("demo")["models"])
        provider_store.set_key("demo", "sk-new")
        # openai-compatible 的策略是换 Key 作废旧目录（权限可能整份变了）
        self.assertEqual(provider_store.catalog_of("demo"), {})

    def test_local_policy_keeps_catalog_on_key_change(self):
        provider_store.upsert_provider({"id": "loc", "base": "http://127.0.0.1:11434/v1",
                                        "policy_id": "local-openai"})
        provider_store.record_catalog("loc", ["loc/m1"], source="remote")
        provider_store.set_key("loc", "whatever")
        self.assertEqual(provider_store.catalog_of("loc")["models"], ["loc/m1"])


# --------------------------------------------------------------- 协议校验

class DomainTaxonomyTests(Base):
    """领域分类（图片 / 文本 / 视频 / 音频 + 多模态）：接入页与应用共用一份口径。

    为什么要钉：分类一旦有两份来源，「连接声明支持视频、模型却挂在图片组」这种
    自相矛盾只能靠人眼看出来。这里钉四件事：词表只有一份、空声明按动作推、
    多模态是判定不是枚举、目录条目带得出「吃什么 → 出什么」。
    """

    def test_vocab_has_four_domains_and_types_grouped(self):
        data = domains.catalog()
        self.assertEqual([d["id"] for d in data["domains"]], ["image", "text", "video", "audio"])
        self.assertIn("multimodal", data["model_domains"])
        # 类型（多模态可选的具体调用方式）按领域分组，且每个都能指回 ops
        grouped = {g["domain"] for g in data["groups"]}
        self.assertEqual(grouped, {"image", "text", "video", "audio"})
        ops_names = {row["op"] for row in data["types"]}
        self.assertIn("image.t2i", ops_names)
        self.assertIn("video.i2v", ops_names)
        self.assertIn("audio.tts", ops_names)

    def test_provider_domains_round_trip_and_fall_back_to_models(self):
        provider_store.upsert_provider({"id": "demo", "label": "示例", "base": "https://x.test",
                                        "domains": ["image", "音频", "video"]})
        self.assertEqual(provider_store.provider_of("demo")["domains"], ["image", "video"])
        # 没声明领域的连接：按它下面的模型汇总（用户在别处加过模型也要显示出来）
        provider_store.upsert_provider({"id": "bare", "label": "未声明", "base": "https://y.test"})
        provider_store.upsert_model({"provider": "bare", "name": "tts", "capability": "audio"})
        rows = {row["id"]: row for row in provider_store.summary()["providers"]}
        self.assertEqual(rows["bare"]["domains_effective"], ["audio"])
        self.assertEqual(rows["demo"]["domains_effective"], ["image", "video"])

    def test_empty_model_domains_derive_from_ops(self):
        info = domains.of({"capability": "image", "capabilities": {"ops": ["image.edit"]}})
        self.assertFalse(info["declared"])
        self.assertEqual(info["domains"], ["image"])
        self.assertEqual(info["io"], {"in": ["text", "image"], "optional": [], "out": ["image"]})
        self.assertFalse(info["multimodal"])

    def test_multimodal_is_a_judgement_not_an_enum(self):
        two_out = domains.of({"capability": "multimodal",
                              "capabilities": {"ops": ["image.t2i", "text.chat"]}})
        self.assertTrue(two_out["multimodal"])
        self.assertEqual(two_out["domains"], ["image", "text"])
        # 「可选素材」不算进「吃什么」：图生视频的参考视频/音频挂了更好，不挂也能跑
        multi_in = domains.io_of(["video.i2v"])
        self.assertEqual(multi_in["in"], ["text", "image"])
        self.assertIn("video", multi_in["optional"])
        self.assertEqual(domains.io_label(multi_in), "文＋图→视")

    def test_registered_model_carries_domains_into_catalog(self):
        provider_store.upsert_provider({"id": "demo2", "label": "示例二", "base": "https://z.test"})
        provider_store.upsert_model({"provider": "demo2", "name": "flux", "capability": "image"})
        row = next(item for item in provider_store.gen_models() if item["id"] == "demo2/flux")
        self.assertEqual(row["domains"], ["image"])
        self.assertEqual(row["domains_label"], ["图片"])
        # 没声明动作时按主领域推 image.t2i：只吃提示词，所以是「文→图」
        self.assertEqual(row["io_label"], "文→图")


class RegisteredModelFacadeTests(Base):
    """登记模型（providers.json）的门面写入：效果示例 cover。

    2026-11-18：应用页点结果图设封面，PATCH 打到 workflow_import 被当成
    「目录只读模型」拒绝；且 gen_models 不输出 cover，写了目录也读不到。
    这两个端点必须一起通，否则用户看到的是「设了没反应 / 刷新又空」。
    """

    def _setup(self):
        provider_store.upsert_provider({
            "id": "demo", "base": "https://api.demo.com",
            "policy_id": "openai-compatible",
        })
        return provider_store.upsert_model({"provider": "demo", "name": "t2i"})

    def test_cover_roundtrip(self):
        row = self._setup()
        mid = row["id"]
        out = provider_store.update_model_facade(mid, {"cover": "/assets/output/demo.png"})
        self.assertEqual(out["cover"], "/assets/output/demo.png")
        # 目录读得回来，应用页刷新才不会变回「还没有效果示例」
        entry = next(m for m in provider_store.gen_models() if m["id"] == mid)
        self.assertEqual(entry["cover"], "/assets/output/demo.png")
        self.assertEqual(provider_store.model_of(mid)["cover"], "/assets/output/demo.png")

    def test_cover_clear(self):
        mid = self._setup()["id"]
        provider_store.update_model_facade(mid, {"cover": "/assets/output/demo.png"})
        out = provider_store.update_model_facade(mid, {"cover": ""})
        self.assertEqual(out["cover"], "")
        self.assertFalse(provider_store.model_of(mid).get("cover"))

    def test_cover_rejects_external_url(self):
        mid = self._setup()["id"]
        with self.assertRaises(Exception):  # workflow_import.ImportFailure
            provider_store.update_model_facade(mid, {"cover": "https://evil.com/x.png"})

    def test_facade_does_not_touch_protocol(self):
        row = self._setup()
        mid = row["id"]
        proto = {"submit": {"path": "/images/generations", "body": {"prompt": "{{prompt}}"}}}
        provider_store.upsert_model({"provider": "demo", "id": mid, "protocol": proto})
        provider_store.update_model_facade(mid, {"cover": "/assets/output/demo.png"})
        self.assertEqual(model_protocol_submit(mid), "/images/generations")


def model_protocol_submit(model_id: str) -> str:
    row = provider_store.model_of(model_id)
    return str(((row or {}).get("protocol") or {}).get("submit", {}).get("path") or "")


class StarterContractTests(Base):
    """目录采纳 / 向导登记：按连接地址分流，别让生图型号变回对话空壳。

    2026-11-18 回归：a2afans 的 policy 是 openai-compatible（目录接口确实是
    OpenAI 风格），一键添加照策略写出 /chat/completions，覆盖掉已修好的生图
    协议，五个型号全 404。这里钉住「base 是 a2afans 就出真生图契约」。
    """

    BASE = "https://openapi.a2afans.cn/api/v1"

    def test_a2afans_base_gets_image_contract(self):
        starter = model_protocol.starter_contract(
            "openai-compatible", "Image 2", {"base": self.BASE})
        proto = model_protocol.validate(starter["protocol"], self.BASE)
        self.assertEqual(proto["submit"]["path"], "/images/generations?mode=async")
        self.assertEqual(proto["response"]["mode"], "async")
        self.assertEqual(proto["poll"]["path"], "/images/tasks/{{task_id}}")
        self.assertEqual(list(starter["params"]), ["prompt", "resolution", "quality", "n"])
        body = proto["submit"]["body"]
        self.assertEqual(body["model"], "Image 2")
        self.assertEqual(body["size"], "{{params.resolution}}")
        self.assertEqual(body["prompt"], "{{prompt}}")
        self.assertNotIn("messages", body)

    def test_base_string_also_routes(self):
        """向导登记只手上有 base 字符串，也要能识别厂商。"""
        starter = model_protocol.starter_contract("openai-compatible", "Image 2", self.BASE)
        self.assertEqual(starter["protocol"]["submit"]["path"],
                         "/images/generations?mode=async")

    def test_other_provider_keeps_policy_default(self):
        starter = model_protocol.starter_contract(
            "openai-compatible", "Image 2", {"base": "https://example.com/v1"})
        self.assertEqual(starter["protocol"]["submit"]["path"], "/chat/completions")
        self.assertEqual(list(starter["params"]), ["prompt"])

    def test_unknown_model_is_not_empty_shell(self):
        starter = model_protocol.starter_contract("openai-compatible", "Image 99", self.BASE)
        proto = model_protocol.validate(starter["protocol"], self.BASE)
        self.assertTrue(proto["submit"]["path"])
        self.assertEqual(list(starter["params"]), ["prompt", "resolution", "quality", "n"])

    def test_4k_only_model_starts_square_and_hides_other_tiers(self):
        starter = model_protocol.starter_contract(
            "openai-compatible", "Image-2.5-Sunburst-原生API", self.BASE)
        res = starter["params"]["resolution"]
        self.assertEqual(res["default"], "2880x2880")
        self.assertEqual({item["tier"] for item in res["options"]}, {"4K"})


class ProtocolValidateTests(Base):
    def base(self) -> dict:
        return {"base": "https://api.demo.com"}

    def proto(self, **over) -> dict:
        proto = json.loads(json.dumps(model_protocol.presets()["rest-async"]))
        for key, value in over.items():
            proto[key] = value
        return proto

    def test_cross_origin_rejected(self):
        proto = self.proto()
        proto["submit"]["path"] = "https://evil.example/steal"
        proto["submit"]["pathMode"] = "origin"
        with self.assertRaises(model_protocol.ProtocolError) as ctx:
            model_protocol.validate(proto, "https://api.demo.com")
        self.assertIn("不同源", str(ctx.exception))

    def test_same_origin_allowed(self):
        proto = self.proto()
        proto["submit"]["path"] = "https://api.demo.com/v2/generate"
        proto["submit"]["pathMode"] = "origin"
        clean = model_protocol.validate(proto, "https://api.demo.com")
        self.assertEqual(clean["submit"]["path"], "https://api.demo.com/v2/generate")

    def test_forbidden_header_rejected(self):
        proto = self.proto()
        proto["submit"]["headers"] = {"Authorization": "Bearer xxx"}
        with self.assertRaises(model_protocol.ProtocolError) as ctx:
            model_protocol.validate(proto, "https://api.demo.com")
        self.assertIn("不许写", str(ctx.exception))

    def test_secret_placeholder_rejected(self):
        for token in ("apiKey", "token", "secret", "password"):
            proto = self.proto()
            proto["submit"]["body"] = {"prompt": "{{prompt}}", "k": "{{" + token + "}}"}
            with self.assertRaises(model_protocol.ProtocolError, msg=token):
                model_protocol.validate(proto, "https://api.demo.com")

    def test_poll_requires_task_id(self):
        proto = self.proto()
        proto["poll"]["path"] = "/v1/fixed"
        with self.assertRaises(model_protocol.ProtocolError) as ctx:
            model_protocol.validate(proto, "https://api.demo.com")
        self.assertIn("task_id", str(ctx.exception))

    def test_async_requires_task_id(self):
        proto = self.proto()
        proto["response"]["taskId"] = ""
        with self.assertRaises(model_protocol.ProtocolError):
            model_protocol.validate(proto, "https://api.demo.com")

    def test_v1_upgrade(self):
        v1 = {"endpoint": "/v1/gen", "method": "post",
              "request": {"prompt": "{{prompt}}"},
              "response": {"mode": "async", "task_id": "data.id", "urls": "data.out",
                           "query": {"endpoint": "/v1/tasks/{{task_id}}", "method": "get"},
                           "status": {"path": "data.state", "success": ["ok"]}}}
        clean = model_protocol.validate(v1, "https://api.demo.com")
        self.assertEqual(clean["version"], 2)
        self.assertEqual(clean["submit"]["method"], "POST")
        self.assertEqual(clean["poll"]["method"], "GET")
        self.assertEqual(clean["response"]["status"]["success"], ["ok"])

    def test_number_clamped(self):
        proto = self.proto()
        proto["poll"]["interval"] = 0.01
        clean = model_protocol.validate(proto, "https://api.demo.com")
        self.assertGreaterEqual(clean["poll"]["interval"], 0.5)


# ------------------------------------------------------------------- 渲染

class RenderTests(Base):
    def provider(self) -> dict:
        return {"base": "https://api.demo.com",
                "auth": {"mode": "header", "header": "Authorization", "prefix": "Bearer "}}

    def test_missing_var_drops_field(self):
        model = {"protocol": model_protocol.presets()["rest-async"]}
        req = model_protocol.build(self.provider(), model,
                                   {"prompt": "猫", "params": {"width": 1024}}, "k")
        # height 没值 → size 整段消失，而不是 "1024x"
        self.assertNotIn("size", req["json"])
        self.assertEqual(req["json"]["prompt"], "猫")

    def test_mixed_template_drops_whole_field(self):
        # 这条是回归用例：曾经把 "{{w}}x{{h}}" 拼成 "1024x" 发给厂商，
        # 对方只回一句「尺寸非法」，用户完全看不出是自己没填 height
        rendered = model_protocol.render("{{a}}x{{b}}", {"a": 1024})
        self.assertIs(rendered, model_protocol.OMIT)

    def test_whole_placeholder_keeps_type(self):
        self.assertEqual(model_protocol.render("{{n}}", {"n": 5}), 5)
        self.assertEqual(model_protocol.render("{{n}}", {"n": "5"}), "5")

    def test_nested_omission(self):
        out = model_protocol.render({"a": {"b": "{{missing}}"}}, {})
        self.assertEqual(out, {"a": {}})

    def test_auth_injected_at_build_time(self):
        model = {"protocol": model_protocol.presets()["rest-async"]}
        req = model_protocol.build(self.provider(), model, {"prompt": "猫"}, "sk-live-key")
        self.assertEqual(req["headers"]["Authorization"], "Bearer sk-live-key")
        # 协议本身（会被存进 json）里不含任何密钥
        self.assertNotIn("sk-live-key", json.dumps(model, ensure_ascii=False))

    def test_query_auth_mode(self):
        provider = {"base": "https://api.demo.com",
                    "auth": {"mode": "query", "query": "api_key"}}
        model = {"protocol": model_protocol.presets()["rest-async"]}
        req = model_protocol.build(provider, model, {"prompt": "猫"}, "sk-q")
        self.assertEqual(req["params"]["api_key"], "sk-q")
        self.assertNotIn("Authorization", req["headers"])

    def test_preview_masks_key(self):
        model = {"protocol": model_protocol.presets()["rest-async"]}
        out = model_protocol.preview(self.provider(), model, {"prompt": "猫"})
        self.assertTrue(out["ok"])
        self.assertNotIn("sk-", json.dumps(out["request"], ensure_ascii=False))
        self.assertIn("********", out["request"]["headers"]["Authorization"])


# --------------------------------------------------------------- HTTP 守卫

class HttpGuardTests(Base):
    def test_200_with_error_body(self):
        body = json.dumps({"error": {"message": "quota exceeded"}})
        self.assertIn("quota exceeded", http_guard.check_response(200, body, "application/json"))

    def test_200_with_code_error(self):
        body = json.dumps({"code": 40001, "msg": "model not found"})
        reason = http_guard.check_response(200, body, "application/json")
        self.assertIn("40001", reason)
        self.assertIn("model not found", reason)

    def test_success_body_is_clean(self):
        body = json.dumps({"code": 0, "data": {"task_id": "t1"}})
        self.assertEqual(http_guard.check_response(200, body, "application/json"), "")
        body2 = json.dumps({"data": {"task_id": "t1"}})
        self.assertEqual(http_guard.check_response(200, body2, "application/json"), "")

    def test_success_false_is_error(self):
        self.assertTrue(http_guard.check_response(200, json.dumps({"success": False}), ""))

    def test_http_error_has_chinese_hint(self):
        reason = http_guard.check_response(401, "nope", "", "sk-abc")
        self.assertIn("401", reason)
        self.assertIn("Key", reason)

    def test_scrub_three_encodings(self):
        key = "sk-ab/cd+ef12345"
        from urllib.parse import quote, quote_plus
        text = f"raw={key} url={quote(key, safe='')} form={quote_plus(key)}"
        out = http_guard.scrub(text, key)
        self.assertNotIn(key, out)
        self.assertNotIn(quote(key, safe=""), out)
        self.assertNotIn(quote_plus(key), out)

    def test_scrub_generic_key_shape(self):
        leak = "sk-" + "abcdefgh12345678"
        out = http_guard.scrub("invalid api key: " + leak)
        self.assertNotIn(leak, out)

    def test_scrub_bearer(self):
        out = http_guard.scrub("Authorization: Bearer abcdefghijklmnop")
        self.assertNotIn("abcdefghijklmnop", out)

    def test_redirect_rules(self):
        allowed = http_guard.redirect_allowed(
            "GET", "https://a.com/x", "https://a.com/y",
            has_custom_headers=False, has_query=False, has_body=False)
        self.assertEqual(allowed, "")
        # 带凭据头、跨源、HTTPS 降级，三种都必须拒
        self.assertTrue(http_guard.redirect_allowed(
            "GET", "https://a.com/x", "https://a.com/y",
            has_custom_headers=True, has_query=False, has_body=False))
        self.assertTrue(http_guard.redirect_allowed(
            "GET", "https://a.com/x", "https://b.com/y",
            has_custom_headers=False, has_query=False, has_body=False))
        self.assertTrue(http_guard.redirect_allowed(
            "GET", "https://a.com/x", "http://a.com/y",
            has_custom_headers=False, has_query=False, has_body=False))
        self.assertTrue(http_guard.redirect_allowed(
            "POST", "https://a.com/x", "https://a.com/y",
            has_custom_headers=False, has_query=False, has_body=True))

    def test_balance_failure_is_none_not_zero(self):
        # 失败必须 None：0 是有效余额，显示成 0 会让用户以为钱用完了
        miss = http_guard.balance_of({"data": {}}, "data.balance")
        self.assertIsNone(miss["value"])
        self.assertFalse(miss["verified"])
        zero = http_guard.balance_of({"data": {"balance": 0}}, "data.balance")
        self.assertEqual(zero["value"], 0.0)
        self.assertTrue(zero["verified"])
        bad = http_guard.balance_of({"data": {"balance": "n/a"}}, "data.balance")
        self.assertIsNone(bad["value"])


# ------------------------------------------------------------------- 执行

class RunTests(Base):
    def provider(self) -> dict:
        return {"base": "https://api.demo.com",
                "auth": {"mode": "header", "prefix": "Bearer "}}

    def model(self) -> dict:
        return {"protocol": model_protocol.presets()["rest-async"]}

    def test_submit_not_retried(self):
        calls = []

        def fake_send(request, timeout, key):
            calls.append(request["url"])
            raise model_protocol.httpx.TimeoutException("boom")

        with mock.patch.object(model_protocol, "_send", fake_send):
            with self.assertRaises(model_protocol.ProtocolError) as ctx:
                model_protocol.submit(self.provider(), self.model(), {"prompt": "猫"}, "k")
        # 付费提交只发一次：重发可能生成两份、扣两次钱
        self.assertEqual(len(calls), 1)
        self.assertIn("没有自动重试", str(ctx.exception))

    def test_poll_retries_then_finishes(self):
        seq = [
            (200, json.dumps({"data": {"task_id": "t1"}}), "application/json"),  # submit
            (503, "busy", ""),                                                   # poll 1
            (200, json.dumps({"data": {"status": "succeeded",
                                       "results": [{"url": "https://cdn.demo/a.png"}]}}),
             "application/json"),                                                # poll 2
        ]
        seen = []

        def fake_send(request, timeout, key):
            seen.append(request["url"])
            return seq.pop(0)

        with mock.patch.object(model_protocol, "_send", fake_send):
            result = model_protocol.run(self.provider(), self.model(), {"prompt": "猫"},
                                        key="k", sleep=lambda s: None)
        self.assertEqual(result["state"], "finished")
        self.assertEqual(result["urls"], ["https://cdn.demo/a.png"])
        self.assertEqual(result["task_id"], "t1")
        self.assertEqual(len(seen), 3)

    def test_poll_gives_up_after_max_retries(self):
        model = self.model()
        model["protocol"]["poll"]["maxRetries"] = 1
        model["protocol"]["poll"]["retryStatuses"] = [503]
        seq = [(200, json.dumps({"data": {"task_id": "t1"}}), "application/json")] + \
              [(503, "busy", "")] * 5

        def fake_send(request, timeout, key):
            return seq.pop(0)

        with mock.patch.object(model_protocol, "_send", fake_send):
            result = model_protocol.run(self.provider(), model, {"prompt": "猫"},
                                        key="k", sleep=lambda s: None)
        self.assertEqual(result["state"], "failed")
        self.assertIn("查询失败", result["message"])

    def test_cancel_does_not_resubmit(self):
        urls = []

        def fake_send(request, timeout, key):
            urls.append(request["url"])
            if request["method"] == "POST":
                return 200, json.dumps({"data": {"task_id": "t1"}}), "application/json"
            return 200, json.dumps({"data": {"status": "running"}}), "application/json"

        with mock.patch.object(model_protocol, "_send", fake_send):
            result = model_protocol.run(self.provider(), self.model(), {"prompt": "猫"},
                                        key="k", sleep=lambda s: None,
                                        should_stop=lambda: True)
        self.assertEqual(result["state"], "canceled")
        self.assertEqual(len([u for u in urls if u.endswith("/v1/generate")]), 1)
        self.assertIn("没有重新提交", result["message"])

    def test_task_failed_reports_reason(self):
        seq = [
            (200, json.dumps({"data": {"task_id": "t1"}}), "application/json"),
            (200, json.dumps({"data": {"status": "failed", "error": "nsfw detected"}}),
             "application/json"),
        ]

        def fake_send(request, timeout, key):
            return seq.pop(0)

        with mock.patch.object(model_protocol, "_send", fake_send):
            result = model_protocol.run(self.provider(), self.model(), {"prompt": "猫"},
                                        key="k", sleep=lambda s: None)
        self.assertEqual(result["state"], "failed")
        self.assertIn("nsfw", result["message"])


# --------------------------------------------------------------- 助手凭据

class AgentKeyTests(Base):
    def test_key_not_written_plain(self):
        agent_store.upsert({"name": "demo", "base_url": "https://api.demo.com/v1",
                            "models": ["m1"], "api_key": "sk-agent-secret"})
        raw = agent_store.FILE.read_text(encoding="utf-8")
        self.assertNotIn("sk-agent-secret", raw)
        public = agent_store.list_agents()[0]
        self.assertTrue(public["has_key"])
        self.assertEqual(public["key_hint"], "••••cret")
        # 运行时仍能取到明文（provider 层靠这个发请求）
        runtime = agent_store.get_agent(public["id"], raw=True)
        self.assertEqual(runtime["_key"], "sk-agent-secret")

    def test_update_without_key_keeps_key(self):
        agent = agent_store.upsert({"name": "demo", "api_key": "sk-keep-me"})
        agent_store.upsert({"temperature": 0.3}, agent["id"])
        runtime = agent_store.get_agent(agent["id"], raw=True)
        self.assertEqual(runtime["_key"], "sk-keep-me")

    def test_clear_sentinel_removes_file(self):
        agent = agent_store.upsert({"name": "demo", "api_key": "sk-temp"})
        agent_store.upsert({"api_key": "__clear__"}, agent["id"])
        runtime = agent_store.get_agent(agent["id"], raw=True)
        self.assertEqual(runtime["_key"], "")
        self.assertFalse((config.DATA_DIR / "secrets" /
                          (agent_store.secret_ref(agent["id"]) + ".key")).is_file())

    def test_legacy_plain_key_migrated(self):
        # 手写一份老格式 json（明文 _key），模拟升级前的数据
        legacy = {"agents": [{"id": "old-1", "name": "老助手",
                              "base_url": "https://api.old.com/v1",
                              "_key": "sk-legacy-plain", "models": ["m"]}],
                  "bindings": {}, "sessions": {}, "deleted": []}
        agent_store.FILE.parent.mkdir(parents=True, exist_ok=True)
        agent_store.FILE.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
        agent_store._MIGRATED[0] = False
        data = agent_store.read()
        self.assertEqual(data["agents"][0]["_key"], "sk-legacy-plain")
        after = json.loads(agent_store.FILE.read_text(encoding="utf-8"))
        self.assertNotIn("_key", after["agents"][0])
        self.assertEqual(after["agents"][0]["key_ref"], "agent_old-1")
        self.assertTrue((config.DATA_DIR / "secrets" / "agent_old-1.key").is_file())

    def test_public_hides_key_fields(self):
        agent_store.upsert({"name": "demo", "api_key": "sk-x"})
        blob = json.dumps(agent_store.state_for("c1"), ensure_ascii=False)
        self.assertNotIn("sk-x", blob)
        self.assertNotIn('"_key"', blob)


class PolicyTests(unittest.TestCase):
    def test_only_streaming_text_can_chat(self):
        self.assertTrue(provider_policies.chat_allowed("openai-compatible"))
        self.assertTrue(provider_policies.chat_allowed("local-openai"))
        # 自定义同步 JSON 协议被拿去聊天必须明确不支持，不能假装可以
        self.assertFalse(provider_policies.chat_allowed("media-sync"))
        self.assertFalse(provider_policies.chat_allowed("media-async"))

    def test_unknown_policy_falls_back(self):
        row = provider_policies.get("no-such-policy")
        self.assertEqual(row["label"], provider_policies.POLICIES[
            provider_policies.DEFAULT_POLICY]["label"])

    def test_catalog_failure_never_success(self):
        for pid in provider_policies.ids():
            self.assertIn(provider_policies.catalog_rule(pid).get("on_failure"),
                          ("keep_last", "static_unverified", "deny_all"))


# ------------------------------------------------------------------ HTTP 门面

class ApiTests(Base):
    """门面层的契约：Key 只能进不能出、错误是 400 不是 500、旧路径一字不动。"""

    def setUp(self) -> None:
        super().setUp()
        from fastapi.testclient import TestClient
        from app.main import app
        # base_url 必须是回环：服务端的 Host 闸只认 127.0.0.1
        self.client = TestClient(app, base_url="http://127.0.0.1")

    def make(self, **over) -> dict:
        payload = {"id": "demo", "label": "演示云", "base": "https://api.demo.com",
                   "policy_id": "openai-compatible"}
        payload.update(over)
        res = self.client.post("/api/model-providers", json=payload)
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()["provider"]

    def test_create_and_set_key_hides_secret(self):
        self.make()
        res = self.client.post("/api/model-providers/demo/key",
                               json={"key": "sk-demo-abcdef123"})
        self.assertEqual(res.status_code, 200, res.text)
        body = res.text
        self.assertNotIn("sk-demo-abcdef123", body)
        self.assertTrue(res.json()["provider"]["has_key"])
        listed = self.client.get("/api/model-providers").text
        self.assertNotIn("sk-demo-abcdef123", listed)

    def test_clear_key(self):
        self.make()
        self.client.post("/api/model-providers/demo/key", json={"key": "sk-demo-abcdef123"})
        res = self.client.post("/api/model-providers/demo/key", json={"key": "__clear__"})
        self.assertFalse(res.json()["provider"]["has_key"])

    def test_missing_key_field_is_400(self):
        self.make()
        res = self.client.post("/api/model-providers/demo/key", json={})
        self.assertEqual(res.status_code, 400)

    def test_model_endpoints(self):
        self.make()
        res = self.client.post("/api/model-providers/demo/models",
                               json={"name": "t2i", "capability": "image"})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["model"]["id"], "demo/t2i")
        listed = self.client.get("/api/model-providers/demo/models").json()
        self.assertEqual(len(listed["models"]), 1)
        res = self.client.delete("/api/model-providers/demo/models/t2i")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(self.client.get("/api/model-providers/demo/models").json()["models"], [])

    def test_delete_provider_with_models_is_400(self):
        self.make()
        self.client.post("/api/model-providers/demo/models", json={"name": "t2i"})
        res = self.client.delete("/api/model-providers/demo")
        self.assertEqual(res.status_code, 400)
        self.assertIn("先删模型", res.json()["detail"])

    def test_validate_reports_cross_origin_as_400(self):
        res = self.client.post("/api/model-protocol/validate", json={
            "base": "https://api.demo.com",
            "protocol": {"version": 2,
                         "submit": {"method": "POST", "path": "https://evil.example/x",
                                    "pathMode": "origin", "body": {}},
                         "response": {"mode": "sync", "urls": "a"}}})
        self.assertEqual(res.status_code, 400)
        self.assertIn("不同源", res.json()["detail"])

    def test_validate_ok(self):
        res = self.client.post("/api/model-protocol/validate", json={
            "base": "https://api.demo.com",
            "protocol": model_protocol.presets()["rest-async"]})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["protocol"]["version"], 2)

    def test_preview_never_calls_network(self):
        self.make()
        res = self.client.post("/api/model-protocol/preview", json={
            "provider": "demo", "model": {"protocol": model_protocol.presets()["rest-async"]},
            "context": {"prompt": "猫"}})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertTrue(res.json()["ok"])
        self.assertIn("/v1/generate", res.json()["request"]["url"])

    def test_policies_listed(self):
        res = self.client.get("/api/model-providers/policies")
        ids = [p["id"] for p in res.json()["policies"]]
        self.assertIn("openai-compatible", ids)
        self.assertIn("media-async", ids)

    def test_old_providers_contract_untouched(self):
        # 旧路径是画布用的「提示词模型下拉」，新表不能把它顶掉
        self.assertEqual(self.client.get("/api/providers").json(), {"providers": []})

    def test_vocab_covers_every_valid_value(self):
        """下拉选项必须来自真的校验表，不能是前端抄的一份。

        前端如果抄一份，后台加一个能力值就会出现「新值选不到」——而且不报错，
        只表现为某个型号永远建不出来。
        """
        res = self.client.get("/api/model-providers/vocab")
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        self.assertEqual(tuple(data["capabilities"]), provider_store.VALID_CAPABILITIES)
        self.assertEqual(tuple(data["billings"]), provider_store.VALID_BILLING)
        self.assertEqual(set(data["auth_modes"]), {"header", "query", "none"})

    def test_preview_body_is_exactly_what_gets_sent(self):
        """预览的 body 必须与生产渲染逐字一致。

        老实现另写了一套「把省略字段标成 ⟨省略⟩」的渲染，结果预览里出现了
        `"size": "⟨省略：变量没有值⟩"` —— 而生产时这个字段**根本不存在**。
        用户照着预览核对字段，核对的是一个不会被发出去的请求。
        这里钉住两件事：省略的字段不出现在 body 里；省略清单如实列出它们。
        """
        self.make()
        proto = {"version": 2,
                 "submit": {"method": "POST", "path": "/v1/generate", "pathMode": "append",
                            "headers": {}, "bodyMode": "json",
                            "body": {"prompt": "{{prompt}}",
                                     "size": "{{params.width}}x{{params.height}}"}},
                 "response": {"mode": "async", "taskId": "data.task_id",
                              "urls": "data.results[].url",
                              "status": {"path": "data.status", "success": ["succeeded"]}},
                 "poll": {"method": "GET", "path": "/v1/tasks/{{task_id}}"}}
        res = self.client.post("/api/model-protocol/preview", json={
            "provider": "demo", "model": {"protocol": proto},
            "context": {"prompt": "一只猫", "params": {"width": 1024}}})
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        body = data["request"]["json"]
        self.assertEqual(body, {"prompt": "一只猫"})
        self.assertNotIn("size", body)
        self.assertIn("size", data["omitted"])
        # 生产侧同一个函数渲染的结果必须一致（不能出现「预览一套、实际一套」）
        produced = model_protocol.build(
            {"base": "https://api.demo.com"}, {"protocol": proto},
            {"prompt": "一只猫", "params": {"width": 1024}}, "k")["json"]
        self.assertEqual(produced, body)

    def test_preview_lists_omitted_fields_in_notes(self):
        self.make()
        proto = {"version": 2,
                 "submit": {"method": "POST", "path": "/v1/x", "pathMode": "append",
                            "bodyMode": "json", "headers": {},
                            "body": {"seed": "{{params.seed}}"}},
                 "response": {"mode": "sync", "urls": "data[].url"}}
        res = self.client.post("/api/model-protocol/preview", json={
            "provider": "demo", "model": {"protocol": proto},
            "context": {"prompt": "猫", "params": {}}})
        notes = " ".join(res.json()["notes"])
        self.assertIn("seed", notes)

    def test_proxy_failure_says_proxy(self):
        """代理挂了不能说「请求失败：ProxyError」——用户看不出是环境问题还是地址填错。"""
        import httpx
        reason = model_protocol._transport_reason(httpx.ProxyError("boom"))
        self.assertIn("代理", reason)
        self.assertNotIn("ProxyError", reason)
        other = model_protocol._transport_reason(httpx.ConnectTimeout("slow"))
        self.assertIn("ConnectTimeout", other)


# --------------------------------------------------- 目录并集（4.20 的回归锁）

class CatalogTests(Base):
    """「模型接入」登记的模型必须在 /api/gen/models 里出现。

    4.19 之前这里是空的：三张表有界面、有协议、有凭据，但目录不并它，等于登记完
    画布里一个都看不到。这条断言就是那次「页面空转」的防回归锁。
    """

    PROTO = {"version": 2,
             "submit": {"path": "/v1/images", "method": "POST", "bodyMode": "json",
                        "body": {"prompt": "{{prompt}}"}},
             "response": {"mode": "sync", "urls": "data.urls"}}

    def _register(self, enabled: bool = True) -> None:
        provider_store.upsert_provider({
            "id": "demo", "label": "Demo 云", "base": "https://api.demo.com",
            "policy_id": provider_policies.DEFAULT_POLICY, "enabled": enabled,
            "auth": {"mode": "header", "header": "Authorization", "prefix": "Bearer "}})
        provider_store.upsert_model({
            "provider": "demo", "name": "t2i", "label": "Demo 文生图",
            "capability": "image", "billing": "free", "protocol": self.PROTO})

    def test_registered_model_lands_in_catalog(self):
        from app import gen_catalog
        self._register()
        rows = [m for m in gen_catalog.models() if m.get("id") == "demo/t2i"]
        self.assertEqual(len(rows), 1, "登记过的模型没进生成目录")
        row = rows[0]
        self.assertTrue(row.get("protocol_v2"), "目录条目缺 protocol_v2：执行侧认不出走哪条路")
        self.assertEqual(row.get("source_kind"), "external")
        self.assertEqual(row.get("provider"), "demo")
        # 没配 Key 时目录要如实说「还差配置」，别让用户以为能直接跑
        self.assertTrue(row.get("needs_config"))
        provider_store.set_key("demo", FAKE_KEY)
        again = [m for m in gen_catalog.models() if m.get("id") == "demo/t2i"][0]
        self.assertFalse(again.get("needs_config"))

    def test_disabled_provider_takes_models_offline(self):
        from app import gen_catalog
        self._register(enabled=False)
        self.assertEqual([m for m in gen_catalog.models() if m.get("id") == "demo/t2i"], [],
                         "连接停用后它的模型还在目录里")

    def test_protocol_request_marks_route(self):
        from app import gen_api
        req = gen_api._protocol_request(
            {"id": "demo/t2i", "provider": "demo"},
            {"prompt": "一只猫", "params": {"size": "512x512"},
             "refs": {"images": ["a.png"]}})
        # 这个标记决定 tasks 走 model_protocol 还是 external_api，写错就静默走错路
        self.assertEqual(req["provider"], "protocol-v2")
        self.assertEqual(req["provider_id"], "demo")
        self.assertEqual(req["params"]["images"], ["a.png"])
        self.assertEqual(req["params"]["model"], "demo/t2i")


# ------------------------------------------------------------------ MCP 服务

class McpServerTests(Base):
    """本项目当 MCP **服务器**：开关、令牌、只读过滤、JSON-RPC 外壳。

    方向别搞反：这里测的不是「登记别人的 MCP 服务」，而是「外面的 AI 连进来
    操作画布」。工具表来自 `scripts/listening_bridge.py`（stdio 模式也用它），
    所以这里只验「过滤与外壳」，不重复验每个工具怎么打 REST——那是 e2e c130 的事。
    """

    def test_defaults_on_and_writable(self):
        """默认是**开着**的（2026-11-26 用户拍板）。

        安全面不靠这两个开关兜底：端点只听回环、令牌必填、写操作由前端交互审批
        （agent_approval.py：拒绝 / 允许一次 / 本会话允许）。所以「装完即开」
        不会变成任何人在局域网里都能操作画布。
        """
        cfg = mcp_server.view()
        self.assertTrue(cfg["enabled"], "默认打开：连进来就能用，不用先进设置开开关")
        self.assertFalse(cfg["read_only"], "默认不是只读：写工具可见，真操作由审批拦")
        self.assertFalse(cfg["allow_lan"], "默认只听本机")
        self.assertTrue(cfg["token"].startswith(mcp_server.TOKEN_PREFIX))
        self.assertIn("•", cfg["token"], "视图里的令牌要遮蔽")
        self.assertNotIn(mcp_server.token_plain(), cfg["token"])
        # 读一次就该落盘：不然界面刷新后令牌又变了
        self.assertTrue(mcp_server.path().is_file())
        self.assertEqual(mcp_server.view()["updated_at"], mcp_server.view()["updated_at"])

    def test_update_switch_and_unknown_keys(self):
        cfg = mcp_server.update({"enabled": True, "read_only": False, "note": "忽略我"})
        self.assertTrue(cfg["enabled"])
        self.assertFalse(cfg["read_only"])
        self.assertNotIn("note", mcp_server.view())
        with self.assertRaises(mcp_server.ConfigError):
            mcp_server.update({"enabled": "maybe"})
        # 布尔字符串照收（前端有时传 "false"）
        self.assertFalse(mcp_server.update({"enabled": "false"})["enabled"])

    def test_tools_hide_writes_when_read_only(self):
        names = {row["name"] for row in mcp_server.tool_rows(True)}
        self.assertIn("canvases_list", names)
        self.assertIn("canvas_get", names)
        for write in ("node_add", "node_patch", "node_connect", "canvas_create",
                      "generation_submit", "task_cancel"):
            self.assertNotIn(write, names, f"只读模式不该放出 {write}")
        full = {row["name"]: row for row in mcp_server.tool_rows(False)}
        self.assertIn("node_add", full)
        self.assertTrue(full["node_add"]["write"])
        self.assertFalse(full["canvas_get"]["write"])
        # 视图跟着 read_only 走
        mcp_server.update({"read_only": True})
        self.assertEqual(mcp_server.view()["tool_count"], len(names))

    def test_authorize_matrix(self):
        token = mcp_server.token_plain()
        # 关掉开关：谁说都不行（默认是开的，所以这里显式关一次）
        mcp_server.update({"enabled": False})
        ok, reason, _ = mcp_server.authorize(f"Bearer {token}", "", "", "127.0.0.1")
        self.assertEqual((ok, reason), (False, "disabled"))
        mcp_server.update({"enabled": True})
        self.assertTrue(mcp_server.authorize(f"Bearer {token}", "", "", "127.0.0.1")[0])
        # 三种带令牌的方式都收（客户端能配的东西不一样）
        self.assertTrue(mcp_server.authorize("", token, "", "127.0.0.1")[0])
        self.assertTrue(mcp_server.authorize("", "", token, "127.0.0.1")[0])
        # 缺 / 错
        self.assertEqual(mcp_server.authorize("", "", "", "127.0.0.1")[1], "unauthorized")
        self.assertEqual(mcp_server.authorize("Bearer wrong", "", "", "127.0.0.1")[1],
                         "unauthorized")
        # 来源：局域网默认拦住，打开 allow_lan 才放
        ok, reason, detail = mcp_server.authorize(f"Bearer {token}", "", "", "192.168.1.9")
        self.assertEqual((ok, reason), (False, "forbidden"))
        self.assertIn("局域网", detail)
        mcp_server.update({"allow_lan": True})
        self.assertTrue(mcp_server.authorize(f"Bearer {token}", "", "", "192.168.1.9")[0])
        # 开了局域网也照样要令牌
        self.assertEqual(mcp_server.authorize("", "", "", "192.168.1.9")[1], "unauthorized")

    def test_rotate_invalidates_old_token(self):
        mcp_server.update({"enabled": True})
        old = mcp_server.token_plain()
        new = mcp_server.rotate()
        self.assertNotEqual(old, new)
        self.assertFalse(mcp_server.authorize(f"Bearer {old}", "", "", "127.0.0.1")[0])
        self.assertTrue(mcp_server.authorize(f"Bearer {new}", "", "", "127.0.0.1")[0])

    def test_initialize_echoes_known_protocol(self):
        msg = {"jsonrpc": "2.0", "id": 7, "method": "initialize",
               "params": {"protocolVersion": "2025-03-26"}}
        out = mcp_server.handle(msg)
        self.assertEqual(out["id"], 7)
        self.assertEqual(out["result"]["protocolVersion"], "2025-03-26")
        self.assertIn("tools", out["result"]["capabilities"])
        self.assertEqual(out["result"]["serverInfo"]["name"], mcp_server.SERVER_NAME)
        # 不认识的版本回最新版，由客户端决定要不要继续
        odd = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                 "params": {"protocolVersion": "1999-01-01"}})
        self.assertEqual(odd["result"]["protocolVersion"], mcp_server.PROTOCOLS[0])

    def test_notifications_and_unknown_method(self):
        self.assertIsNone(mcp_server.handle(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertIsNone(mcp_server.handle(
            {"jsonrpc": "2.0", "method": "notifications/cancelled",
             "params": {"requestId": 1}}))
        ping = mcp_server.handle({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        self.assertEqual(ping["result"], {})
        bad = mcp_server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/delete"})
        self.assertEqual(bad["error"]["code"], -32601)
        not_obj = mcp_server.handle(["nope"])
        self.assertEqual(not_obj["error"]["code"], -32600)

    def test_write_tool_rejected_in_read_only(self):
        mcp_server.update({"enabled": True, "read_only": True})
        out = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                 "params": {"name": "node_add",
                                            "arguments": {"canvas_id": "x", "type": "prompt"}}})
        # 只读模式下写工具连清单都不出现，所以这里是「没有这个工具」而不是「被拒绝」
        self.assertTrue(out["result"]["isError"])
        self.assertIn("没有这个工具", out["result"]["content"][0]["text"])
        # 关掉只读后，同样的调用会走到「只读拒绝」分支之外（这里没有真画布，报错也算走通）
        mcp_server.update({"read_only": False})
        self.assertIn("node_add", {r["name"] for r in mcp_server.tool_rows()})

    def test_unknown_tool_is_error_result(self):
        mcp_server.update({"enabled": True})
        out = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                 "params": {"name": "canvas_nuke", "arguments": {}}})
        self.assertTrue(out["result"]["isError"])
        self.assertIn("没有这个工具", out["result"]["content"][0]["text"])
        missing = mcp_server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                     "params": {"arguments": {}}})
        self.assertEqual(missing["error"]["code"], -32602)

    def test_stats_recorded(self):
        mcp_server.update({"enabled": True})
        mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": "canvas_nuke", "arguments": {}}}, client="1.2.3.4")
        mcp_server.flush()
        stats = mcp_server.view()["stats"]
        self.assertEqual(stats["calls"], 1)
        self.assertEqual(stats["errors"], 1)
        self.assertEqual(stats["last_tool"], "canvas_nuke")
        self.assertEqual(stats["last_client"], "1.2.3.4")

    def test_selfcheck_follows_switch(self):
        # 默认开着，所以要显式关一次才测得到「关」的那一支
        mcp_server.update({"enabled": False})
        off = mcp_server.selfcheck()
        self.assertFalse(off["ok"])
        self.assertIn("开关", off["detail"])
        mcp_server.update({"enabled": True})
        on = mcp_server.selfcheck()
        self.assertTrue(on["ok"], on["detail"])
        self.assertGreater(on["tools"], 0)
        self.assertGreater(on["write_tools"], 0, "默认不是只读，写工具要如实计入")
        # 切到只读：写工具从自检里消失，detail 也说明
        mcp_server.update({"read_only": True})
        ro = mcp_server.selfcheck()
        self.assertEqual(ro["write_tools"], 0, "只读模式下不该报可写工具")
        self.assertIn("只读", ro["detail"])


class ThreadTests(Base):
    """会话线程：一个画布多条对话，互不覆盖。

    这里最容易出的错不是「新建不成功」，而是**保存落在错的线程上**——
    用户切到第 2 条对话，旧的那条被新消息覆盖，历史直接丢。
    """

    def test_new_canvas_has_one_thread(self):
        box = agent_threads.list_threads("cnv-a", "ag-1")
        self.assertEqual(len(box["threads"]), 1)
        self.assertEqual(box["current"], box["threads"][0]["id"])

    def test_threads_are_isolated(self):
        first = agent_threads.list_threads("cnv-a", "ag-1")["current"]
        agent_threads.save_messages("cnv-a", "ag-1", [{"role": "user", "content": "第一批"}], first)
        made = agent_threads.create("cnv-a", "ag-1", "第二批")
        second = made["current"]
        self.assertNotEqual(first, second)
        agent_threads.save_messages("cnv-a", "ag-1", [{"role": "user", "content": "第二批"}], second)
        # 第二条写完之后，第一条必须原样还在
        self.assertEqual(agent_threads.load_messages("cnv-a", "ag-1", first)[0]["content"], "第一批")
        self.assertEqual(agent_threads.load_messages("cnv-a", "ag-1", second)[0]["content"], "第二批")

    def test_switch_and_delete(self):
        agent_threads.list_threads("cnv-a", "ag-1")
        made = agent_threads.create("cnv-a", "ag-1", "临时")
        tid = made["current"]
        agent_threads.switch("cnv-a", "ag-1", tid)
        self.assertEqual(agent_threads.list_threads("cnv-a", "ag-1")["current"], tid)
        agent_threads.delete("cnv-a", "ag-1", tid)
        box = agent_threads.list_threads("cnv-a", "ag-1")
        self.assertNotIn(tid, [t["id"] for t in box["threads"]])
        self.assertTrue(box["current"], "删掉当前线程后必须落回另一条，不能没有当前线程")

    def test_legacy_session_migrates(self):
        """老数据只有 sessions：第一次访问要搬进线程，不能直接看不到。"""
        agent_store.mutate(lambda data: data["sessions"].update(
            {"cnv-old::ag-1": [{"role": "user", "content": "很久以前的对话"}]}))
        box = agent_threads.list_threads("cnv-old", "ag-1")
        self.assertEqual(len(box["threads"]), 1)
        self.assertEqual(box["threads"][0]["count"], 1)
        self.assertIn("很久以前", box["threads"][0]["title"])
        self.assertNotIn("cnv-old::ag-1", agent_store.read()["sessions"], "迁移后不该留两份")

    def test_title_follows_first_message(self):
        tid = agent_threads.list_threads("cnv-a", "ag-1")["current"]
        agent_threads.save_messages("cnv-a", "ag-1", [
            {"role": "user", "content": "把书店那个镜头改成夜景"}], tid)
        row = agent_threads.list_threads("cnv-a", "ag-1")["threads"][0]
        self.assertIn("书店", row["title"])

    def test_overview_groups_by_canvas(self):
        """任务台左栏：跨画布汇总，按画布分组，空会话不占位。

        这里最容易错的两处：把空线程也列出来（侧栏一屏「新会话」），
        以及分组顺序不按活跃时间（用户最近干的那摊事被压到底下）。
        """
        first = agent_threads.list_threads("cnv-a", "ag-1")["current"]
        agent_threads.save_messages("cnv-a", "ag-1", [
            {"role": "user", "content": "第一批分镜"}], first)
        made = agent_threads.create("cnv-b", "ag-1", "")
        agent_threads.save_messages("cnv-b", "ag-1", [
            {"role": "user", "content": "另一块画布的事"}], made["current"])

        box = agent_threads.overview()
        ids = [group["canvas_id"] for group in box["groups"]]
        self.assertIn("cnv-a", ids)
        self.assertIn("cnv-b", ids)
        stamps = [group["updated_at"] for group in box["groups"]]
        self.assertEqual(stamps, sorted(stamps, reverse=True), "分组要按最近活跃排，不是按建画布顺序")
        self.assertGreaterEqual(box["total"], 2)
        for group in box["groups"]:
            self.assertTrue(group["threads"], group)
            for thread in group["threads"]:
                self.assertGreater(thread["count"], 0, thread)
        # 分组里只留最近几条：侧栏是导航，不是台账
        self.assertLessEqual(len(agent_threads.overview(max_groups=1)["groups"]), 1)

    def test_overview_skips_empty_drafts(self):
        agent_threads.create("cnv-empty", "ag-1", "")     # 新建但一句没说
        agent_threads.create("cnv-empty", "ag-1", "")
        box = agent_threads.overview()
        self.assertNotIn("cnv-empty", [group["canvas_id"] for group in box["groups"]])


class EventLogTests(Base):
    def test_records_and_filters(self):
        agent_events.record("info", "tool.done", "建节点完成", canvas_id="cnv-a", tool="node_create", ms=12)
        agent_events.record("error", "tool.error", "生成失败", canvas_id="cnv-a", tool="node_generate")
        agent_events.record("info", "chat.done", "别的画布", canvas_id="cnv-b")
        rows = agent_events.list_events(canvas_id="cnv-a")
        self.assertEqual(len(rows["events"]), 2)
        self.assertEqual(rows["counts"]["error"], 1)
        only_error = agent_events.list_events(canvas_id="cnv-a", level="error")
        self.assertEqual(len(only_error["events"]), 1)
        self.assertEqual(only_error["events"][0]["tool"], "node_generate")
        self.assertEqual(only_error["events"][0]["text"], "生成失败")

    def test_newest_first_and_clear(self):
        for i in range(3):
            agent_events.record("info", "note", f"第{i}条", canvas_id="cnv-a")
        rows = agent_events.list_events(canvas_id="cnv-a")["events"]
        self.assertEqual(rows[0]["text"], "第2条")
        self.assertEqual(agent_events.clear("cnv-a"), 3)
        self.assertEqual(agent_events.list_events(canvas_id="cnv-a")["events"], [])


# ------------------------------------------------------- 厂商预设 + 新建连接向导

class VendorWizardTests(Base):
    """厂商预设（`workflows/_spec/vendors.json`）与向导的三条边界。

    这一层最容易出的事不是「点不到」，而是**界面在说谎**：
      - 内置候选被渲染成「厂商目录已验证」；
      - 型号名被小写化后发给上游（`Image 2.5 Sunburst` → 404）；
      - 同一家建第二份连接时静默改 id，用户不知道自己改的是哪条。
    用例按这三条锁，不锁样式。
    """

    def setUp(self) -> None:
        super().setUp()
        from fastapi.testclient import TestClient
        from app.main import app
        self.client = TestClient(app, base_url="http://127.0.0.1")

    def vendors(self) -> dict:
        res = self.client.get("/api/model-providers/vendors")
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    def test_vendor_table_comes_from_config(self):
        data = self.vendors()
        self.assertGreaterEqual(data["spec_version"], 1)
        self.assertEqual(data["path"], "workflows/_spec/vendors.json")
        self.assertEqual(data["errors"], [], "内置配置自己有错，先修配置")
        ids = [v["id"] for v in data["vendors"]]
        self.assertIn("a2afans", ids)
        for v in data["vendors"]:
            self.assertTrue(v["sites"], v["id"])
            for site in v["sites"]:
                self.assertTrue(site["base"].startswith(("http://", "https://")), site)
            self.assertIn(v["policy_id"], provider_policies.ids())
            self.assertTrue(v["label"] and v["abbr"], v["id"])
        # 邀请链接属于配置：换一条推广链接只改 JSON，不该动代码
        a2 = [v for v in data["vendors"] if v["id"] == "a2afans"][0]
        self.assertIn("a2afans.cn", a2["console"])
        self.assertTrue(a2["models"], "a2afans 的预设型号丢了")
        self.assertEqual(a2["models"][0]["capability_label"], "图片")

    def test_bad_vendor_row_is_skipped_with_reason(self):
        vendor, error = vendor_catalog._clean_vendor({"id": "no-site", "label": "没地址"})
        self.assertIsNone(vendor)
        self.assertIn("sites", error)
        vendor, error = vendor_catalog._clean_vendor({
            "id": "bad-policy", "policy_id": "nope", "sites": [{"base": "https://a.example.com"}]})
        self.assertIsNone(vendor)
        self.assertIn("policy_id", error)
        # 合法的一条必须能过：地址末尾斜杠会被吃掉，缺认证按 Authorization: Bearer
        vendor, error = vendor_catalog._clean_vendor({
            "id": "ok-one", "sites": [{"base": "https://a.example.com/v1/"}]})
        self.assertEqual(error, "")
        self.assertEqual(vendor["sites"][0]["base"], "https://a.example.com/v1")
        self.assertEqual(vendor["auth"]["header"], "Authorization")

    def test_capability_classifier_has_one_implementation(self):
        """弹窗里的分类必须与落盘后的分类一致（曾经两边各一份词表）。"""
        self.assertEqual(provider_wizard.guess_capability("seedance-2", "openai-compatible"), "video")
        self.assertEqual(vendor_catalog.classify_one("seedance-2")["capability"], "video")
        # 猜不出来按策略分组兜底：对话组 → text，不是 image
        self.assertEqual(provider_wizard.guess_capability("qqq-unnamed", "openai-compatible"), "text")

    def test_commit_uses_vendor_id_and_keeps_model_case(self):
        res = self.client.post("/api/provider-wizard/commit", json={
            "vendor_id": "a2afans", "key": FAKE_KEY,
            "models": [{"name": "Image 2.5 Sunburst", "label": "Image 2.5", "capability": "image"}],
        })
        self.assertEqual(res.status_code, 200, res.text)
        self.assertNotIn(FAKE_KEY, res.text, "响应里出现了明文 Key")
        provider = provider_store.provider_of("a2afans")
        self.assertEqual(provider["base"], "https://openapi.a2afans.cn/api/v1")
        self.assertEqual(provider["domains"], ["image", "text"], "预设的领域没带过来")
        model = provider_store.model_of("a2afans/image-2.5-sunburst")
        self.assertIsNotNone(model)
        self.assertEqual(model["name"], "Image 2.5 Sunburst", "型号名被改成小写了，上游会 404")
        self.assertIn("Image 2.5 Sunburst",
                      json.dumps(model["protocol"], ensure_ascii=False),
                      "协议里烤的必须是真实型号名")
        # 预设型号 ≠ 已验证权限
        catalog = provider_store.catalog_of("a2afans")
        self.assertEqual(catalog["source"], "static_unverified")
        self.assertTrue(catalog["warning"])

    def test_second_connection_for_same_vendor_is_409(self):
        payload = {"vendor_id": "deepseek", "key": FAKE_KEY,
                   "models": [{"name": "deepseek-chat"}]}
        first = self.client.post("/api/provider-wizard/commit", json=payload)
        self.assertEqual(first.status_code, 200, first.text)
        again = self.client.post("/api/provider-wizard/commit", json=payload)
        self.assertEqual(again.status_code, 409, again.text)
        self.assertIn("已经有一份连接", again.json()["detail"])
        self.assertEqual(len([p for p in provider_store.providers() if p["id"] == "deepseek"]), 1)

    def test_catalog_source_is_remote_only_after_a_real_fetch(self):
        res = self.client.post("/api/provider-wizard/commit", json={
            "vendor_id": "siliconflow", "key": FAKE_KEY, "catalog_source": "remote",
            "catalog": [{"name": "Qwen/Qwen3-8B"}],
            "models": [{"name": "Qwen/Qwen3-8B", "capability": "text"}],
        })
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(provider_store.catalog_of("siliconflow")["source"], "remote")
        self.assertEqual(provider_store.model_of("siliconflow/qwen-qwen3-8b")["name"], "Qwen/Qwen3-8B")

    def test_catalog_reuses_saved_agent_key(self):
        """设置 →「AI 助手」的「拉取模型」：前端拿不到明文 Key，只传 agent_id。

        2026-11-28 用户口径「之前的拉模型也需要」。这条端口本来就是只读探测，
        这里钉住三件事：① 缺 Key 时按 id 取一次服务端已存的值（否则存过 Key 的
        助手永远 401）；② 地址也能从助手补；③ 明文 Key 既不出现在响应里，
        也不会顺手把 providers.json 写脏（草稿不落盘）。
        """
        agent = agent_store.upsert({
            "name": "DS-flash", "base_url": "https://api.deepseek.com/v1",
            "api_key": FAKE_KEY, "models": ["deepseek-chat"], "enabled": True})
        before = json.dumps(provider_store.providers(), ensure_ascii=False)
        seen: dict = {}

        def fake_probe(draft, path, method, key):
            seen["key"] = key
            seen["base"] = draft.get("base")
            seen["path"] = path
            return {"ok": True, "status": 200, "latency_ms": 1,
                    "models": ["deepseek-chat", "deepseek-reasoner"]}

        with mock.patch.object(provider_wizard.model_protocol, "probe",
                               side_effect=fake_probe):
            res = self.client.post("/api/provider-wizard/catalog",
                                   json={"agent_id": agent["id"]})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(seen["key"], FAKE_KEY, "没复用服务端已存的 Key")
        self.assertEqual(seen["base"], "https://api.deepseek.com/v1", "地址没从助手补上")
        self.assertEqual(seen["path"], "/models", "拉清单只能打只读的 /models")
        body = res.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["count"], 2)
        self.assertTrue(all("uses" in row for row in body["models"]), "型号缺用途标注")
        self.assertNotIn(FAKE_KEY, res.text, "响应里出现了明文 Key")
        self.assertEqual(json.dumps(provider_store.providers(), ensure_ascii=False), before,
                         "只读探测写脏了 providers.json")

    def test_model_rows_dedupe_case_insensitively(self):
        rows = provider_wizard._model_rows(
            {"models": [{"name": "Image 2"}, {"name": "image 2"}]}, "openai-compatible")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["real"], "Image 2")

    def test_vendor_needs_key_and_at_least_one_model(self):
        no_model = self.client.post("/api/provider-wizard/commit",
                                    json={"vendor_id": "moonshot", "key": FAKE_KEY})
        self.assertEqual(no_model.status_code, 400)
        self.assertIn("模型", no_model.json()["detail"])
        no_key = self.client.post("/api/provider-wizard/commit", json={
            "vendor_id": "moonshot", "models": [{"name": "kimi-k2"}]})
        self.assertEqual(no_key.status_code, 400)
        self.assertIn("Key", no_key.json()["detail"])
        # 校验失败不许留下半成品连接
        self.assertIsNone(provider_store.provider_of("moonshot"))



class ModelTaxonomyTests(Base):
    """两轴标准（2026-11-26）：用途（AI 助手 / 画布生成）× 能力（文本/图片/音频/视频）。

    要钉住的是一件容易悄悄退化的事：**两块清单不许互相串**。
    助手下拉里出现生图模型，用户选中必然 400；画布生图菜单里出现 deepseek-chat，
    用户会以为它能画图。两边都「选了没用、还不报错」，是最难排查的一类。
    """

    PID = "tax-vendor"

    def setUp(self) -> None:
        super().setUp()
        from fastapi.testclient import TestClient
        from app.main import app
        self.client = TestClient(app, base_url="http://127.0.0.1")
        provider_store.upsert_provider({
            "id": self.PID, "label": "分类测试", "base": "https://api.example.com/v1",
            "policy_id": provider_policies.DEFAULT_POLICY, "auth": {"mode": "none"}})

    def _model(self, name: str, **extra) -> dict:
        body = {"provider": self.PID, "name": name}
        body.update(extra)
        return provider_store.upsert_model(body)

    def test_vocab_exposes_two_axes(self):
        data = self.client.get("/api/model-providers/vocab").json()
        uses = {row["id"]: row for row in data["uses"]}
        self.assertEqual(set(uses), {"chat", "generate"})
        self.assertEqual(data["domains"]["standard"]["axes"], ["uses", "kinds"])
        # 助手的产物恒为文字；「能看图 / 能听音」是可勾的能力，不是产物
        self.assertEqual(uses["chat"]["outputs"], ["text"])
        self.assertIn("image", uses["chat"]["kinds"])
        self.assertIn("audio", uses["chat"]["kinds"])
        self.assertNotIn("video", uses["chat"]["kinds"])
        # 生成勾的就是产物
        for kind in ("image", "video", "audio"):
            self.assertIn(kind, uses["generate"]["kinds"])

    def test_chat_model_never_reaches_canvas(self):
        row = self._model("deepseek-chat", capability="image",
                          uses=["chat"], domains=["text", "image"])
        self.assertEqual(row["kinds"], ["text"], "助手模型能「看图」，但产物是文字")
        self.assertEqual(row["capability"], "text", "主产物由用途收口，别留 image")
        self.assertEqual(row["domains"], ["text", "image"], "能看图要留住，助手读图靠它")
        ids = [item["id"] for item in provider_store.gen_models()]
        self.assertNotIn(row["id"], ids, "对话模型不许进画布生成目录")

    def test_generate_model_never_reaches_assistant(self):
        from app.agent_providers import openai_http
        chat = self._model("glm-4-flash", capability="text", uses=["chat"])
        image = self._model("flux-dev", capability="image", uses=["generate"])
        names = openai_http.models_of({"provider_ref": self.PID, "model_ref": chat["id"]})
        self.assertIn("glm-4-flash", names)
        self.assertNotIn("flux-dev", names, "生图模型不许出现在助手模型候选里")

    def test_multi_kind_model_shows_in_every_node_type(self):
        row = self._model("omni-maker", capability="image",
                          kinds=["image", "video"], uses=["generate"])
        self.assertEqual(row["kinds"], ["image", "video"])
        self.assertEqual(row["capability"], "image", "主产物取第一项")
        gen = [item for item in provider_store.gen_models() if item["id"] == row["id"]][0]
        # 勾了两个产物 = 多模态条目：画布的图片页与视频页都能选到
        self.assertEqual(gen["kind"], "multimodal")
        self.assertEqual(gen["kinds"], ["image", "video"])

    def test_legacy_row_without_kinds_keeps_one_output(self):
        # 老数据没有 kinds：产物只按主产物算，不把 domains 里的输入模态当产物——
        # 否则图生视频模型会出现在图片节点菜单里（AGENTS 14 的互斥红线）
        self.assertEqual(domains.outputs_of({"capability": "video",
                                             "domains": ["video", "image"]}), ["video"])
        self.assertEqual(domains.kinds_of({"capability": "image"}), ["image"])
        self.assertEqual(domains.uses_of({"capability": "text"}), ["chat"])

    def test_text_model_without_uses_never_derives_generate(self):
        """派生路径的回归锁：没有 `uses` 的文本模型只能进助手侧。

        2026-11-26 实测踩到的坑：`uses_of()` 原来拿「ops 非空」判生成，而文本
        模型的 ops 就是 `['text.chat']`，于是 glm 的 13 个模型在接入页两组全中、
        画布生图菜单里也能选到 glm-4.5。原有用例都显式传了 `uses`，绕过了派生，
        所以没抓到——这里专门测「不传 uses」。
        """
        # 函数级：带 text.chat 动作的文本模型仍只是对话
        self.assertEqual(
            domains.uses_of({"capability": "text", "kinds": ["text"],
                             "ops": ["text.chat"]}), ["chat"])
        self.assertEqual(
            domains.uses_of({"capability": "text",
                             "capabilities": {"ops": ["text.chat"]}}), ["chat"],
            "从 capabilities.ops 里读到对话动作也不能判生成")
        # 生成侧照旧
        self.assertEqual(
            domains.uses_of({"capability": "image", "kinds": ["image"],
                             "ops": ["image.text2img"]}), ["generate"])
        # 老口径 multimodal 两边都算，保持兼容
        self.assertEqual(domains.uses_of({"capability": "multimodal"}), ["chat", "generate"])

        # 端到端：只给 capability 的模型，summary 派生后不能进生成目录
        row = self._model("legacy-chat", capability="text")
        names = [item["id"] for item in provider_store.gen_models()]
        self.assertNotIn(row["id"], names, "纯文本模型进了画布生成目录")
        derived = [item for item in provider_store.summary()["models"]
                   if item["id"] == row["id"]][0]
        self.assertEqual(derived["uses"], ["chat"])
        self.assertEqual(derived["kinds"], ["text"])

    def test_vendor_classify_returns_use_and_kinds(self):
        row = vendor_catalog.classify_one("deepseek-chat", group="对话")
        self.assertEqual(row["uses"], ["chat"])
        self.assertEqual(row["kinds"], ["text"])
        video = vendor_catalog.classify_one("seedance-1.0-pro", group="对话")
        self.assertEqual(video["uses"], ["generate"])
        self.assertEqual(video["kinds"], ["video"])


class CatalogAdoptTests(Base):
    """目录导入要能只导勾上的（2026-11-26 用户口径）。

    为什么必须有：厂商目录动辄十几个型号，全导会把画布节点菜单和助手下拉
    一起塞满，用户还得逐条删。「一键导入」保留，但要能先取消几个。
    """

    PID = "adopt-vendor"

    def setUp(self) -> None:
        super().setUp()
        from fastapi.testclient import TestClient
        from app.main import app
        self.client = TestClient(app, base_url="http://127.0.0.1")
        provider_store.upsert_provider({
            "id": self.PID, "label": "导入测试", "base": "https://api.example.com/v1",
            "policy_id": provider_policies.DEFAULT_POLICY, "auth": {"mode": "none"}})
        provider_store.catalog_result(self.PID, fetched=["Model A", "Model B", "Model C"])

    def test_adopt_only_selected_names(self):
        dry = self.client.post(f"/api/model-providers/{self.PID}/catalog/adopt",
                               json={"names": ["Model B"]}).json()
        self.assertEqual([row["name"] for row in dry["plan"]], ["Model B"],
                         "预演只该回勾上的那些")
        done = self.client.post(f"/api/model-providers/{self.PID}/catalog/adopt",
                                json={"names": ["Model B"], "apply": True}).json()
        # added 回的是 slug（落盘时 upsert_model 才补 provider 前缀）
        self.assertEqual(done["added"], ["model-b"])
        self.assertEqual([row["name"] for row in provider_store.models(self.PID)],
                         ["Model B"], "没勾的型号被一起导进来了")

    def test_adopt_ignores_names_outside_catalog(self):
        ghost = self.client.post(f"/api/model-providers/{self.PID}/catalog/adopt",
                                 json={"names": ["Model Z"], "apply": True}).json()
        self.assertEqual(ghost["plan"], [], "目录里没有的名字不该造出幽灵模型")
        self.assertEqual(provider_store.models(self.PID), [])

    def test_adopt_star_still_takes_everything(self):
        # 「全选未导入」按钮走的就是所有名字；后端这条不能因为自选而退化
        done = self.client.post(f"/api/model-providers/{self.PID}/catalog/adopt",
                                json={"names": "*", "apply": True}).json()
        self.assertEqual(len(done["added"]), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
