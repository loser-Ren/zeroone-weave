# -*- coding: utf-8 -*-
"""附件图片 → 模型能看的 data URL（app/agent_vision.py）。

这一层唯一的难点是**「发不出图」有五种完全不同的原因**，而用户在界面上看到的
都是同一句「我看不到图」：附件不是图片、文件找不到、图太大、解码失败、模型
压根没有视觉能力。前四种在这里静默跳过（文字清单仍在），最后一种必须在
消息里明说 —— 所以两类都要有用例钉住，否则下次改渲染又会退回到「沉默失败」。
"""
from __future__ import annotations

import atexit
import base64
import io
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 导入 app.config 会建 data/assets 目录：指向临时目录，别在仓库里留东西。
if not os.environ.get("SIMPLE_HOME"):
    _HOME = tempfile.mkdtemp(prefix="libtvs-vision-")
    os.environ["SIMPLE_HOME"] = _HOME
    atexit.register(shutil.rmtree, _HOME, True)

from PIL import Image  # noqa: E402

from app import agent_vision as av  # noqa: E402


def make_image(path: Path, size: tuple[int, int], alpha: bool = False) -> Path:
    mode = "RGBA" if alpha else "RGB"
    color = (200, 30, 30, 120) if alpha else (200, 30, 30)
    Image.new(mode, size, color).save(path)
    return path


def decode(url: str) -> tuple[str, Image.Image]:
    """data URL → (mime, 解出来的图)，顺便验证前缀形状合法。"""
    head, _, data = url.partition(",")
    assert head.startswith("data:image/") and head.endswith(";base64"), head
    return head[5:head.index(";")], Image.open(io.BytesIO(base64.b64decode(data)))


class VisionSupportTest(unittest.TestCase):
    """模型到底会不会看图 —— 猜错了要么白花钱，要么白等一轮。"""

    def test_model_name_heuristic(self):
        cases = {
            "deepseek-chat": False,          # 用户实际配的那个：纯文本
            "deepseek-v4-pro": False,        # 官方模型表里也是 text-only
            "deepseek-flash": True,          # V4.1 Flash 原生多模态
            "gpt-4o": True,
            "qwen-vl-max": True,
            "glm-4v-plus": True,
            "llama3.1": False,
        }
        for name, want in cases.items():
            self.assertEqual(av.supports_images({"models": [name]}), want, name)

    def test_explicit_flag_wins_over_name(self):
        # 名字里看不出来的自建网关：显式 on 才发图
        agent = {"models": ["my-gateway-7b"], "vision": "on"}
        self.assertTrue(av.supports_images(agent))
        # 反过来：名字像视觉模型但其实是纯文本，off 直接掐掉，不发注定被拒的图
        agent = {"models": ["fake-flash-proxy"], "vision": "off"}
        self.assertFalse(av.supports_images(agent))
        # 存成布尔也认（老配置/手改 json）
        self.assertTrue(av.supports_images({"models": ["x"], "vision": True}))
        self.assertFalse(av.supports_images({"models": ["gpt-4o"], "vision": False}))
        # auto 等于没写，回到按名字猜
        self.assertTrue(av.supports_images({"models": ["gpt-4o"], "vision": "auto"}))

    def test_pick_model_only_switches_without_explicit_choice(self):
        agent = {"models": ["deepseek-chat", "deepseek-flash", "deepseek-v4-pro"]}
        self.assertEqual(av.pick_model(agent, ""), ("deepseek-flash", "deepseek-chat"))
        # 用户点名了就不替他换
        self.assertEqual(av.pick_model(agent, "deepseek-v4-pro"), ("deepseek-v4-pro", ""))
        # 主模型本来就能看图：不换
        self.assertEqual(av.pick_model({"models": ["gpt-4o", "qwen-vl-max"]}, ""),
                         ("gpt-4o", ""))
        # 一个能看图的都没有：保持原样，让上层去说「看不到图」
        self.assertEqual(av.pick_model({"models": ["deepseek-chat"]}, ""),
                         ("deepseek-chat", ""))

    def test_text_only_note_names_the_model(self):
        note = av.text_only_note({"models": ["deepseek-chat"]})
        self.assertIn("deepseek-chat", note)
        self.assertIn("deepseek-flash", note, "要给出能看图的替代型号，否则用户没得选")


class _ImageFiles(unittest.TestCase):
    """把 `/assets/...` 指到临时目录里造的几个真文件上。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="libtvs-vision-img-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self._real = av.media.resolve_local_media
        self.files: dict[str, Path] = {}

        def fake_resolve(url: str):
            return self.files.get(str(url))

        av.media.resolve_local_media = fake_resolve
        self.addCleanup(setattr, av.media, "resolve_local_media", self._real)

    def attach(self, name: str, size=(64, 48), alpha: bool = False) -> dict:
        path = make_image(self.dir / name, size, alpha)
        url = "/assets/input/" + name
        self.files[url] = path
        return {"name": name, "kind": "image", "url": url, "size": path.stat().st_size}

    def fake_media(self, name: str, data: bytes = b"\x00\x00\x00\x20ftypisom") -> str:
        """造一个**不是图**的文件（mp4/mp3）：只占位，PIL 会拒它。"""
        path = self.dir / name
        path.write_bytes(data)
        url = "/assets/input/" + name
        self.files[url] = path
        return url

    def node_ref(self, ident: str, name: str, image: str = "", type_: str = "image",
                 **extra) -> dict:
        return dict({"kind": "node", "id": ident, "name": name, "type": type_,
                     "image": self.attach(image or (ident + ".png"))["url"], **extra})


class VisionBuildTest(_ImageFiles):
    """附件 → data URL：尺寸、编码、跳过规则。"""

    def test_opaque_image_becomes_jpeg_data_url(self):
        urls = av.build([self.attach("a.png")])
        self.assertEqual(len(urls), 1)
        mime, img = decode(urls[0])
        self.assertEqual(mime, "image/jpeg", "没有透明通道就该压成 JPEG，省带宽")
        self.assertEqual(img.size, (64, 48))

    def test_alpha_image_keeps_png(self):
        urls = av.build([self.attach("alpha.png", alpha=True)])
        mime, img = decode(urls[0])
        self.assertEqual(mime, "image/png", "有透明通道转 JPEG 会把底填黑")
        self.assertEqual(img.mode, "RGBA")

    def test_large_image_is_downscaled(self):
        urls = av.build([self.attach("big.png", size=(3000, 2000))])
        _, img = decode(urls[0])
        self.assertLessEqual(max(img.size), av.MAX_SIDE, "长边没压到 %d 以内" % av.MAX_SIDE)
        self.assertAlmostEqual(img.size[0] / img.size[1], 1.5, delta=0.01,
                               msg="缩放不许改画幅比例")

    def test_skips_non_images_and_missing_files(self):
        rows = [
            {"name": "a.mp3", "kind": "audio", "url": "/assets/input/a.mp3"},
            {"name": "gone.png", "kind": "image", "url": "/assets/input/gone.png"},
            {"name": "remote.png", "kind": "image", "url": "https://example.com/x.png"},
            {"name": "no-url.png", "kind": "image"},
        ]
        self.assertEqual(av.build(rows), [])

    def test_respects_image_limit(self):
        rows = [self.attach("p%d.png" % i) for i in range(5)]
        self.assertEqual(len(av.build(rows, limit=2)), 2)

    def test_tolerates_broken_file(self):
        path = self.dir / "broken.png"
        path.write_bytes(b"not a png at all")
        self.files["/assets/input/broken.png"] = path
        self.assertEqual(av.build([{"name": "broken.png", "kind": "image",
                                    "url": "/assets/input/broken.png"}]), [],
                         "坏图要跳过，不能把整轮对话拖崩")

    def test_digest_keeps_reference_when_image_skipped(self):
        # 图没发出去，但文件名仍在清单里 —— 助手还得靠它去引用画布素材
        from app.routes_agent import _attachment_digest
        text = _attachment_digest([{"name": "参考图.png", "kind": "image",
                                    "url": "/assets/input/x.png", "size": 12}])
        self.assertIn("参考图.png", text)
        self.assertIn("/assets/input/x.png", text)


class MentionVisionTest(_ImageFiles):
    """`@` 点名的图片节点 / 素材也要变成像素。

    用户实测：@ 了一个图片节点，助手回「工具只返回元数据，我看不到图片内容」。
    那句话在旧实现里是**准确的**——`@` 只发 id + 文字，`node.get` 也不返图。
    这一组用例钉住「像素真的从引用里出来了」，以及最容易错的一点：图与 id 的
    对应顺序（错一位就会把 A 的脸写到 B 上，而且看不出来）。
    """

    def test_image_ref_becomes_data_url(self):
        ref = self.node_ref("node_ab12", "参考图_A1")
        shots = av.build_ref_images([ref])
        self.assertEqual(len(shots), 1)
        label, data = shots[0]
        self.assertIn("node_ab12", label, "标签里必须有 id，模型才知道这张图是哪个节点")
        self.assertIn("参考图_A1", label)
        mime, img = decode(data)
        self.assertEqual(mime, "image/jpeg")

    def test_asset_ref_uses_url(self):
        asset = {"kind": "asset", "id": "asset_9f8", "name": "街景.png",
                 "assetKind": "image", "url": self.attach("street.png")["url"]}
        shots = av.build_ref_images([asset])
        self.assertEqual(len(shots), 1)
        self.assertIn("素材 asset_9f8", shots[0][0])

    def test_non_image_refs_are_ignored(self):
        video = {"kind": "node", "id": "node_v", "name": "合成台", "type": "video",
                 "url": self.fake_media("clip.mp4")}
        audio = {"kind": "asset", "id": "asset_a", "name": "配乐.mp3",
                 "assetKind": "audio", "url": self.fake_media("bgm.mp3")}
        self.assertFalse(av.has_ref_images([video, audio]))
        self.assertEqual(av.build_ref_images([video, audio]), [],
                         "视频/音频节点别去试解码，白花 CPU 还可能切错模型")

    def test_order_follows_mentions_and_dedupes(self):
        a = self.node_ref("node_a", "甲")
        b = self.node_ref("node_b", "乙")
        shots = av.build_ref_images([b, a, b])
        self.assertEqual([label.split("「")[0].strip() for label, _ in shots],
                         ["节点 node_b", "节点 node_a"],
                         "顺序必须跟 @ 的清单一致；同一个对象 @ 两次只发一张")

    def test_limit_applies(self):
        refs = [self.node_ref("node_%d" % i, "图%d" % i) for i in range(6)]
        self.assertEqual(len(av.build_ref_images(refs, limit=3)), 3)


class VisionRoundTest(_ImageFiles):
    """_vision_round：切换模型 / 文案 / 图片预算，三件事必须同源。"""

    def test_mention_image_switches_to_vision_model(self):
        from app.routes_agent import _vision_round
        agent = {"models": ["deepseek-chat", "deepseek-flash"]}
        out = _vision_round(agent, "", [], [self.node_ref("node_ab12", "参考图_A1")])
        self.assertEqual(out["model"], "deepseek-flash", "有引用图也要切视觉模型")
        self.assertEqual(len(out["images"]), 1)
        self.assertIn("deepseek-chat", out["switch_note"])
        self.assertIn("图1 → 节点 node_ab12", out["image_note"])
        self.assertIn("node.get", out["image_note"],
                      "要明确告诉模型别再去找工具要图，否则它还会说看不到")
        self.assertEqual(out["vision_note"], "")

    def test_pure_text_agent_gets_note_not_silence(self):
        from app.routes_agent import _vision_round
        out = _vision_round({"models": ["deepseek-chat"]}, "", [],
                            [self.node_ref("node_ab12", "参考图_A1")])
        self.assertEqual(out["images"], [], "看不了图就一张都别发，省得被上游拒")
        self.assertIn("deepseek-flash", out["vision_note"])
        self.assertEqual(out["image_note"], "", "没发图就不能说「已附图片」")

    def test_video_only_ref_does_not_switch(self):
        from app.routes_agent import _vision_round
        agent = {"models": ["deepseek-chat", "deepseek-flash"]}
        video = {"kind": "node", "id": "node_v", "type": "video", "name": "合成台",
                 "url": self.fake_media("clip.mp4")}
        out = _vision_round(agent, "", [], [video])
        self.assertEqual(out["model"], "", "只有视频引用不该触发换模型")
        self.assertEqual(out["images"], [])
        self.assertEqual(out["switch_note"] + out["vision_note"] + out["image_note"], "")

    def test_mention_images_win_the_budget(self):
        from app.routes_agent import _vision_round
        agent = {"models": ["deepseek-flash"]}
        attachments = [self.attach("u%d.png" % i) for i in range(4)]
        out = _vision_round(agent, "", attachments, [self.node_ref("node_ab12", "参考图")])
        self.assertEqual(len(out["images"]), av.MAX_IMAGES, "总数不能超上限")
        self.assertIn("图1 → 节点 node_ab12", out["image_note"],
                      "用户亲手 @ 的那张必须留下，被截的应该是附件")



if __name__ == "__main__":
    unittest.main()
