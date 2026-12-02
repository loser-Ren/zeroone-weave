# -*- coding: utf-8 -*-
"""灵感市集（app/inspiration.py）的边界。

这一层有三处容易静默出错，测试就盯着这三处：
  * 条目数据本身（id 唯一、示例图文件名对得上、尺寸齐全）—— 错一条，前端就是一张空卡；
  * 收藏状态落盘（收藏一条灵感不碰 SQLite，写坏 JSON 会导致「收藏了但刷新就没了」）；
  * 入库必须**复制**一份到 _library，不能原地登记示例图 —— 否则用户在资产库里
    「彻底删除」会把市集源图删掉，卡片永远变成「未随包分发」（这个坑已经踩过一次）。
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import inspiration, prompt_sources  # noqa: E402


class ItemsTest(unittest.TestCase):
    """本地精选条目。2026-11-19 条目已整批下线（`ITEMS` 为空），
    这批用例在空表时跳过——重新上架条目后自动恢复，不用改测试。"""

    @unittest.skipUnless(inspiration.ITEMS, "精选条目已清空（本地精选已下线）")
    def test_ids_unique_and_fields_complete(self):
        ids = [item["id"] for item in inspiration.ITEMS]
        self.assertEqual(len(ids), len(set(ids)))
        for item in inspiration.ITEMS:
            for key in ("id", "title", "category", "style", "prompt", "image", "aspect"):
                self.assertTrue(str(item.get(key) or "").strip(), f"{item.get('id')} 缺 {key}")
            self.assertTrue(item["image"].endswith(".png"))
            params = item.get("params") or {}
            self.assertGreater(int(params.get("width") or 0), 0, item["id"])
            self.assertGreater(int(params.get("height") or 0), 0, item["id"])
            self.assertIn(item["category"], {"人物", "场景", "道具", "动物", "服装", "风格"})

    @unittest.skipUnless(inspiration.ITEMS, "精选条目已清空（本地精选已下线）")
    def test_model_labels_are_known(self):
        known = {"moss", "krea2", "mj", "qwen"}
        for item in inspiration.ITEMS:
            self.assertIn(str(item.get("model") or ""), known, item["id"])


class ListTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.state = self.tmp / "state.json"
        self.patch = patch.object(inspiration, "STATE_FILE", self.state)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self._tmp.cleanup()

    @unittest.skipUnless(inspiration.ITEMS, "精选条目已清空（本地精选已下线）")
    def test_filters(self):
        cat = inspiration.list_items(category="人物")
        self.assertTrue(cat["items"])
        self.assertTrue(all(row["category"] == "人物" for row in cat["items"]))

        style = inspiration.list_items(style="国风")
        self.assertTrue(all(row["style"] == "国风" for row in style["items"]))

        probe = inspiration.ITEMS[0]
        hit = inspiration.list_items(q=probe["title"][:2])
        self.assertTrue(any(row["id"] == probe["id"] for row in hit["items"]))
        self.assertEqual(inspiration.list_items(q="不可能出现的词")["total"], 0)

    def test_facets_match_items(self):
        facets = inspiration.facets()
        self.assertEqual(facets["total"], len(inspiration.ITEMS))
        self.assertEqual(sum(row["count"] for row in facets["categories"]), len(inspiration.ITEMS))

    @unittest.skipUnless(inspiration.ITEMS, "精选条目已清空（本地精选已下线）")
    def test_favorite_persists(self):
        fav_id = inspiration.ITEMS[0]["id"]
        item = inspiration.set_favorite(fav_id, True)
        self.assertTrue(item["favorite"])
        self.assertTrue(self.state.is_file())
        raw = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertIn(fav_id, raw["favorites"])

        # 读回：另一次查询也要看到收藏，且收藏项排在前面
        rows = inspiration.list_items()["items"]
        self.assertTrue(rows[0]["favorite"])
        self.assertEqual(rows[0]["id"], fav_id)

        again = inspiration.set_favorite(fav_id, False)
        self.assertFalse(again["favorite"])
        self.assertEqual(inspiration.facets()["favorites"], 0)

    @unittest.skipIf(inspiration.ITEMS, "精选有条目时该用例不适用（空表契约）")
    def test_empty_local_market(self):
        """精选清空后：列表/分面都要能正常回 0，不能靠「反正有条目」蒙混过去。"""
        page = inspiration.list_items()
        self.assertEqual(page["total"], 0)
        self.assertEqual(page["items"], [])
        self.assertFalse(page["has_more"])
        facets = inspiration.facets()
        self.assertEqual(facets["total"], 0)
        self.assertEqual(facets["categories"], [])
        self.assertEqual(facets["styles"], [])

    def test_unknown_id(self):
        with self.assertRaises(KeyError):
            inspiration.get_item("no-such-item")
        with self.assertRaises(KeyError):
            inspiration.set_favorite("no-such-item", True)


@unittest.skipUnless(inspiration.ITEMS, "精选条目已清空（本地精选已下线）")
class CollectTest(unittest.TestCase):
    """入库必须复制独立副本，不能把市集源图登记成资产本体。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.images = self.tmp / "inspiration"
        self.images.mkdir()
        self.library = self.tmp / "library"
        self.state = self.tmp / "state.json"
        self.item = inspiration.ITEMS[0]
        (self.images / self.item["image"]).write_bytes(b"fake-png-bytes")
        self.patches = [
            patch.object(inspiration, "IMAGE_DIR", self.images),
            patch.object(inspiration, "STATE_FILE", self.state),
            patch.object(inspiration.config, "LIBRARY_DIR", self.library),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in self.patches:
            patcher.stop()
        self._tmp.cleanup()

    def test_collect_copies_into_library(self):
        captured: dict = {}

        def fake_capture(payload):
            captured.update(payload)
            return {"id": "asset1", "url": "u", "name": payload["name"]}

        # get_asset 也要 patch：详情会拿 asset_id 回查一次，查不到就当作「已删」自愈掉
        with patch.object(inspiration.assets, "capture", fake_capture), \
                patch.object(inspiration.assets, "get_asset", lambda aid: {"id": aid}):
            result = inspiration.collect(self.item["id"])

        self.assertEqual(result["asset"]["id"], "asset1")
        self.assertTrue(result["item"]["collected"])
        owned = Path(captured["path"])
        self.assertNotEqual(owned.parent, self.images, "入库文件不能落在市集源图目录")
        self.assertTrue(owned.is_file())
        self.assertEqual(owned.read_bytes(), b"fake-png-bytes")
        self.assertIn("灵感市集", captured["tags"])
        self.assertEqual(captured["source"], "inspiration")
        # 源图必须还在
        self.assertTrue((self.images / self.item["image"]).is_file())

    def test_collected_marker_heals_when_asset_deleted(self):
        # 曾经入库过，但用户在资产库彻底删了：市集不该还挂着「已入库」
        with inspiration.LOCK:
            state = inspiration._read_state()
            state["collected"] = {self.item["id"]: {"asset_id": "gone", "at": 1}}
            inspiration._write_state(state)
        with patch.object(inspiration.assets, "get_asset", lambda aid: None):
            item = inspiration.get_item(self.item["id"])
        self.assertFalse(item["collected"])
        self.assertEqual(item["asset_id"], "")
        # 磁盘上的标记也要真的清掉，不然下次又显示已入库
        self.assertNotIn(self.item["id"], inspiration._read_state().get("collected") or {})

    def test_missing_image_reports_clearly(self):
        (self.images / self.item["image"]).unlink()
        with self.assertRaises(FileNotFoundError):
            inspiration.collect(self.item["id"])


@unittest.skipUnless(inspiration.ITEMS, "精选条目已清空（本地精选已下线）")
class PackTest(unittest.TestCase):
    def test_pack_shape(self):
        item = inspiration.ITEMS[0]
        pack = inspiration.prompt_pack(item["id"])
        self.assertEqual(pack["id"], item["id"])
        self.assertTrue(pack["prompt"])
        self.assertIn("width", pack["params"])
        self.assertTrue(pack["image_url"].startswith("/assets/output/inspiration/"))
        self.assertEqual(pack["model_hint"], item["model"])


if __name__ == "__main__":
    unittest.main()


class RemoteSourceTest(unittest.TestCase):
    """远端来源：缓存读取、分页、收藏、入库、URL 归一。

    不打网络：条目缓存直接写盘（`_write_cache` 会写 fetched_at=now，判为新鲜），
    自定义来源的地址校验用 patch 掉的 fetch_payload 顶替。
    """

    SID = "custom-test01"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.cache = self.tmp / "cache"
        self.covers = self.tmp / "covers"
        self.library = self.tmp / "library"
        self.state = self.tmp / "state.json"
        self.custom = self.tmp / "prompt_sources.json"
        self.custom.write_text(json.dumps({
            "custom": [{"id": self.SID, "name": "测试库",
                        "url": "https://example.com/prompts.json", "note": "t"}],
            "disabled": [],
        }, ensure_ascii=False), encoding="utf-8")
        self.patches = [
            patch.object(inspiration, "STATE_FILE", self.state),
            patch.object(inspiration.config, "LIBRARY_DIR", self.library),
            patch.object(prompt_sources, "CUSTOM_FILE", self.custom),
            patch.object(prompt_sources, "CACHE_DIR", self.cache),
            patch.object(prompt_sources, "COVER_DIR", self.covers),
        ]
        for patcher in self.patches:
            patcher.start()
        prompt_sources._MEM.clear()
        prompt_sources._FETCHING.clear()
        prompt_sources._ERRORS.clear()
        prompt_sources._write_cache(self.SID, [
            {"id": "p:aaa", "title": "海报 A", "prompt": "一张人物海报", "coverUrl": "https://img/a.jpg",
             "tags": ["海报"], "author": "甲"},
            {"id": "p:bbb", "title": "场景 B", "prompt": "城市夜景", "coverUrl": "https://img/b.jpg"},
            {"id": "p:ccc", "title": "", "prompt": "一只猫坐在窗台", "coverUrl": ""},
        ])

    def tearDown(self):
        for patcher in self.patches:
            patcher.stop()
        prompt_sources._MEM.clear()
        self._tmp.cleanup()

    def test_stable_ids_and_paging(self):
        page = inspiration.list_items(source=self.SID, limit=2)
        self.assertEqual(page["total"], 3)
        self.assertEqual(len(page["items"]), 2)
        self.assertTrue(page["has_more"])
        self.assertTrue(page["items"][0]["id"].startswith(f"src:{self.SID}:"))
        self.assertTrue(page["items"][0]["remote"])

        tail = inspiration.list_items(source=self.SID, limit=2, offset=2)
        self.assertEqual(len(tail["items"]), 1)
        self.assertFalse(tail["has_more"])
        # 标题空的一条退到提示词首句，不能显示成空卡
        self.assertTrue(tail["items"][0]["title"])

        again = inspiration.list_items(source=self.SID, limit=2)
        self.assertEqual([r["id"] for r in page["items"]], [r["id"] for r in again["items"]])

    def test_disabled_source_is_empty(self):
        prompt_sources.set_source(self.SID, enabled=False)
        self.assertEqual(inspiration.list_items(source=self.SID)["total"], 0)
        self.assertEqual(inspiration.facets(source=self.SID)["total"], 0)
        prompt_sources.set_source(self.SID, enabled=True)
        self.assertEqual(inspiration.list_items(source=self.SID)["total"], 3)

    def test_favorite_and_pack_for_remote(self):
        item_id = inspiration.list_items(source=self.SID)["items"][0]["id"]
        self.assertTrue(inspiration.set_favorite(item_id, True)["favorite"])
        self.assertEqual(inspiration.facets(source=self.SID)["favorites"], 1)

        pack = inspiration.prompt_pack(item_id)
        self.assertTrue(pack["remote"])
        self.assertEqual(pack["negative_prompt"], "")
        self.assertEqual(pack["params"], {})
        self.assertEqual(pack["source"], self.SID)
        self.assertIn("/api/inspirations/cover", pack["image_url"])

    def test_collect_remote_downloads_cover(self):
        item_id = inspiration.list_items(source=self.SID)["items"][0]["id"]
        fake = self.tmp / "cover.png"
        fake.write_bytes(b"fake-cover-bytes")
        captured: dict = {}

        def fake_capture(payload):
            captured.update(payload)
            return {"id": "asset-remote", "url": "u", "name": payload["name"]}

        with patch.object(prompt_sources, "cover_file", lambda url, width=0: fake), \
                patch.object(inspiration.assets, "capture", fake_capture), \
                patch.object(inspiration.assets, "get_asset", lambda aid: {"id": aid}):
            result = inspiration.collect(item_id)

        self.assertEqual(result["asset"]["id"], "asset-remote")
        self.assertTrue(result["item"]["collected"])
        owned = Path(captured["path"])
        self.assertTrue(owned.is_file())
        self.assertEqual(owned.read_bytes(), b"fake-cover-bytes")
        self.assertIn("来源/测试库", captured["tags"])

    def test_github_blob_url_normalized(self):
        self.assertEqual(
            prompt_sources.normalize_url(
                "https://github.com/foo/bar/blob/main/data/prompts.json"),
            "https://raw.githubusercontent.com/foo/bar/main/data/prompts.json")
        self.assertEqual(prompt_sources.normalize_url("ftp://x/y.json"), "")
        self.assertEqual(
            prompt_sources.mirror_url(
                "https://raw.githubusercontent.com/foo/bar/main/data/prompts.json"),
            "https://cdn.jsdelivr.net/gh/foo/bar@main/data/prompts.json")

    def test_add_source_validates_payload(self):
        with patch.object(prompt_sources, "fetch_payload",
                          lambda url: [{"title": "x", "prompt": "y"}]):
            added = prompt_sources.add_source("我加的库", "https://example.com/x.json")
        self.assertTrue(added["builtin"] is False)
        self.assertTrue(prompt_sources.get_source(added["id"]))
        # 新建的源不删除别人，也不重复叠自己
        with patch.object(prompt_sources, "fetch_payload",
                          lambda url: [{"title": "x", "prompt": "y"}]):
            again = prompt_sources.add_source("改个名", "https://example.com/x.json")
        self.assertEqual(again["id"], added["id"])
        rows = [r for r in prompt_sources.all_sources() if r["id"] == added["id"]]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "改个名")

    def test_builtin_cannot_be_removed(self):
        with self.assertRaises(ValueError):
            prompt_sources.remove_source("banana-prompt-quicker")

    # ---- 封面本地化：镜像兜底 / 统计 / 预取 ----

    def test_cover_candidates_fallbacks(self):
        # 直连可达的：先直连，再镜像兜底（图床封 UA 时还有第二条路）
        cands = prompt_sources._cover_candidates(
            "https://raw.githubusercontent.com/a/b/c.jpg", 360)
        self.assertEqual(cands[0][0], "https://raw.githubusercontent.com/a/b/c.jpg")
        self.assertTrue(cands[-1][0].startswith("https://wsrv.nl/?"))
        self.assertIn("w=360", cands[-1][0])
        # 已知直连被掐的域名：别白等超时，直接走镜像
        cands = prompt_sources._cover_candidates("https://pbs.twimg.com/media/x.jpg", 360)
        self.assertEqual(len(cands), 1)
        self.assertIn("w=360", cands[0][0])
        # camo 代理：先把十六进制编码的原地址解出来直连
        hexed = "https://example.com/a.png".encode().hex()
        cands = prompt_sources._cover_candidates(
            f"https://camo.githubusercontent.com/abc/{hexed}", 0)
        self.assertEqual(cands[0][0], "https://example.com/a.png")

    def test_cover_path_is_disk_only(self):
        url = "https://img/a.jpg"
        self.assertIsNone(prompt_sources.cover_path(url, 360))
        prompt_sources.COVER_DIR.mkdir(parents=True, exist_ok=True)
        target = prompt_sources.COVER_DIR / f"{prompt_sources._cover_key(url)}-w360.jpg"
        target.write_bytes(b"x" * 100)
        self.assertEqual(prompt_sources.cover_path(url, 360), target)
        # 换宽度不该命中另一份
        self.assertIsNone(prompt_sources.cover_path(url, 1100))

    def test_cache_stats_legacy_and_clear(self):
        prompt_sources.COVER_DIR.mkdir(parents=True, exist_ok=True)
        url = "https://img/a.jpg"
        key = prompt_sources._cover_key(url)
        (prompt_sources.COVER_DIR / f"{key}-w360.jpg").write_bytes(b"x" * 100)
        (prompt_sources.COVER_DIR / f"{key}-w420.jpg").write_bytes(b"y" * 50)
        stats = prompt_sources.cache_stats(force=True)
        self.assertEqual(stats["files"], 2)
        self.assertEqual(stats["legacy"]["files"], 1)          # 420 是老尺寸
        row = next(r for r in stats["sources"] if r["id"] == self.SID)
        self.assertEqual(row["cached"], 1)                     # 只有 360 算「已本地化」
        result = prompt_sources.clear_covers(legacy=True)
        self.assertEqual(result["removed"], 1)
        self.assertTrue((prompt_sources.COVER_DIR / f"{key}-w360.jpg").is_file())
        result = prompt_sources.clear_covers("")
        self.assertEqual(result["removed"], 1)
        self.assertEqual(list(prompt_sources.COVER_DIR.glob("*.jpg")), [])

    def test_prefetch_skips_existing(self):
        prompt_sources.COVER_DIR.mkdir(parents=True, exist_ok=True)
        key = prompt_sources._cover_key("https://img/a.jpg")
        (prompt_sources.COVER_DIR / f"{key}-w360.jpg").write_bytes(b"x" * 50)
        calls: list = []

        def fake(url, width=0, timeout=12):
            calls.append(url)
            path = prompt_sources.COVER_DIR / f"{prompt_sources._cover_key(url)}-w360.jpg"
            path.write_bytes(b"y" * 30)
            return path

        with patch.object(prompt_sources, "cover_file", fake):
            prompt_sources.start_prefetch("")
            for _ in range(200):
                if not prompt_sources.prefetch_state()["running"]:
                    break
                time.sleep(0.02)

        state = prompt_sources.prefetch_state()
        self.assertFalse(state["running"])
        self.assertEqual(state["skip"], 1)      # a.jpg 已有，不重下
        self.assertEqual(state["ok"], 1)        # 只有 b.jpg 要下（ccc 没封面）
        self.assertEqual(calls, ["https://img/b.jpg"])


class RemoteSourceAdaptTest(unittest.TestCase):
    """第二批 GitHub 源的字段适配：不联网，纯函数验证映射与相对封面补齐。"""

    def test_builtin_sources_have_explicit_urls(self):
        by_id = {s["id"]: s for s in prompt_sources.BUILTIN_SOURCES}
        for sid in ("benyshen-image-prompts", "nexra-ai-image-prompts",
                    "useneospark-gpt-image-2", "bigpeng-gpt-image-2"):
            self.assertIn(sid, by_id)
            self.assertTrue(by_id[sid].get("url", "").startswith("https://"))
            self.assertTrue(by_id[sid].get("field_map", {}).get("prompt"))
            self.assertTrue(by_id[sid].get("repo", "").startswith("https://github.com/"))

    def test_all_sources_uses_explicit_url(self):
        rows = {s["id"]: s for s in prompt_sources.all_sources()}
        self.assertEqual(rows["benyshen-image-prompts"]["url"],
                         "https://raw.githubusercontent.com/benyshen/awesome-image-prompts/main/data/prompts.json")
        # 老源仍走聚合 dist
        self.assertEqual(rows["banana-prompt-quicker"]["url"],
                         prompt_sources.BASE_URL + "/banana-prompt-quicker.json")

    def test_field_map_renames_upstream_keys(self):
        src = prompt_sources.get_source("nexra-ai-image-prompts")
        raw = {"prompt": "a cat", "title": "猫", "image_url": "data/images/cat.jpg",
               "seo_keywords": ["cat", "cute"], "source_url": "https://x/cat", "author": "neo"}
        item = prompt_sources.normalize(src, raw)
        self.assertEqual(item["prompt"], "a cat")
        self.assertEqual(item["title"], "猫")
        self.assertEqual(item["tags"], ["cat", "cute"])
        self.assertEqual(item["author"], "neo")
        self.assertEqual(item["source_url"], "https://x/cat")
        self.assertTrue(item["cover"].endswith("/data/images/cat.jpg"))

    def test_relative_cover_is_absolute(self):
        src = prompt_sources.get_source("benyshen-image-prompts")
        item = prompt_sources.normalize(src, {"prompt": "x", "image": "images/case2.jpg"})
        self.assertEqual(item["cover"],
                         "https://raw.githubusercontent.com/benyshen/awesome-image-prompts/main/data/images/case2.jpg")
        # 已有 http 的封面不动
        src2 = prompt_sources.get_source("bigpeng-gpt-image-2")
        item2 = prompt_sources.normalize(src2, {"prompt": "x", "image_url": "https://pbs.twimg.com/a.jpg"})
        self.assertEqual(item2["cover"], "https://pbs.twimg.com/a.jpg")

    def test_legacy_source_behavior_unchanged(self):
        src = prompt_sources.get_source("banana-prompt-quicker")
        item = prompt_sources.normalize(src, {
            "prompt": "hello", "title": "hi", "coverUrl": "https://img/a.jpg",
            "referenceImageUrls": ["https://img/b.jpg"], "tags": ["t"], "author": "a"})
        self.assertEqual(item["cover"], "https://img/a.jpg")
        self.assertEqual(item["ref_count"], 1)
        self.assertEqual(item["tags"], ["t"])
        self.assertEqual(item["title"], "hi")

    def test_categories_classified_from_mapped_tags(self):
        src = prompt_sources.get_source("benyshen-image-prompts")
        item = prompt_sources.normalize(src, {"prompt": "gen", "category": "海报设计"})
        self.assertEqual(item["category"], "风格")

    def test_wrap_cases_unpacked_without_network(self):
        # fetch_payload 的 wrap 解析：用假 _http_get 验证 cases 包装层能被拆开
        payload = json.dumps({"cases": [{"prompt": "one", "title": "A"},
                                        {"prompt": "two", "title": "B"}]})
        with patch.object(prompt_sources, "_http_get", return_value=payload.encode("utf-8")):
            rows = prompt_sources.fetch_payload("https://raw.githubusercontent.com/x/y/main/cases.json",
                                                wrap="cases")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["title"], "A")
