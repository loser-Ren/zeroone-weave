# -*- coding: utf-8 -*-
"""品牌图形单一来源：各页侧栏左上角那个图标只从这里出，改图改这里再跑一遍。

为什么要有这个脚本
------------------
2026-11-20 用户反馈「每页的图标要统一，不要随便变」。16 个自建页 + 画布页各自手写
内联 SVG，一共散出 6 种图形（四宫格 / 文件夹 / 三横线 / 五角星 / 箭头 / 任务列表），
同一个产品在不同页面看着像不同的东西。逐个手改治不了根 —— 下一个新增页面还会再变一次。

所以：图形只有一份常量（BRAND_SVG），页面由脚本写入，`--check` 拦住手改
（`tests/test_core.py::test_brand_icon_is_uniform_across_pages` 每次门禁都会跑）。

图形定哪一版
------------
2026-12-03 用户定案（零一织影品牌化）：**织影框** —— 圆角影像框 + 经纬交叉织线 +
中心镜头点。品牌从「听音」（音频）改为「零一织影 / ZeroOneWeave」（影像编织），
图形语言随之从波形柱换成「帧 + 织」：外框是一张画面，内部两条交叉线是经纬编织，
中心点是镜头/焦点。21px 下三层各自独立可读，深浅主题都成立。

历史（波形柱时代，勿再翻烧饼）：
  ① 各页自己的功能 SVG → 6 种图形，看着像六个产品；
  ② 统一成资产页那个**文件夹** → 与品牌无关，被否；
  ③ 三横线 + 轨外圆点 → 21px 下圆点孤立成「三条线 + 一颗球」；
  ④ 三横线 + 贯穿播放头 → 读成「清单 + 筛选」；
  ⑤ 五根波形柱（2026-11-20 定案）→ 音频时代唯一不需要附加元素就能认出的形状，
     随 12-03 品牌改名退役。
一并否决、不要重提：声波扩散（像 wifi）、单轨 + 进度头（像加号）、四轨时间线（像筛选器）、
音量阶梯（像文字段落）、双轨 + 播放头（像滑块）、三横线任何变体（骨架本身不传达音频）。

favicon（static/images/logo.png）与侧栏同构，用 `--icon` 从同一份几何重画：
标签页图标和侧栏方块是一个产品标识的两处露出，不该各长一样。

用法
----
    python scripts/brand_icon_sync.py           # 把各页统一成 BRAND_SVG（幂等）
    python scripts/brand_icon_sync.py --check    # 只校验；有页面不一致退出码 2
    python scripts/brand_icon_sync.py --icon     # 顺手按同一份几何重画 favicon
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"
ICON_PNG = STATIC / "images" / "logo.png"

# 唯一来源。纯 currentColor，不写死任何底色（换主题不出白边/黑芯）。
#
# 图形：织影框 —— 「零一织影」的一眼识别，也是视频/影像创作的通用语言。
#   · 外框：圆角矩形（3.2,3.2 → 20.8,20.8，r=4.4，描边 2）= 一张影像帧/画布；
#   · 经纬：两条交叉斜线（7,17→17,7 与 7,7→17,17，描边 1.8，opacity .55）= 编织；
#   · 中心：实心圆（cx=12,cy=12,r=2.5）= 镜头 / 画面焦点。
#   · 三层在 21px 下各自独立：外框定边界、斜线给动势、圆点落视觉重心。
BRAND_SVG = (
    '<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">'
    '<rect x="3.2" y="3.2" width="17.6" height="17.6" rx="4.4" stroke="currentColor" stroke-width="2"/>'
    '<path d="M7 17 L17 7 M7 7 L17 17" stroke="currentColor" stroke-width="1.8" '
    'stroke-linecap="round" opacity=".55"/>'
    '<circle cx="12" cy="12" r="2.5" fill="currentColor"/>'
    "</svg>"
)

# 两种品牌位：自建页 <div class="brand-logo">，画布页基线里的 <a class="h3-logo">
PATTERNS = (
    re.compile(r'(<div class="brand-logo">)(\s*)(<svg[\s\S]*?</svg>)'),
    re.compile(r'(<a class="h3-logo"[^>]*>)(\s*)(<svg[\s\S]*?</svg>)'),
)


def _norm(svg: str) -> str:
    """比形状不比排版：压掉所有空白，属性顺序不同算不一致（故意从严）。"""
    return re.sub(r"\s+", " ", svg).strip()


WANT = _norm(BRAND_SVG)


def pages() -> list[Path]:
    return sorted(p for p in STATIC.glob("*.html"))


def scan() -> tuple[list[tuple[Path, str]], list[tuple[Path, str]]]:
    """返回 (需要修的, 本来就对的)。"""
    todo, ok = [], []
    for page in pages():
        text = page.read_text(encoding="utf-8")
        hits = [m.group(3) for pat in PATTERNS for m in pat.finditer(text)]
        if not hits:
            continue
        if all(_norm(h) == WANT for h in hits):
            ok.append((page, hits[0]))
        else:
            todo.append((page, hits[0]))
    return todo, ok


def sync() -> int:
    changed = []
    for page in pages():
        text = page.read_text(encoding="utf-8")
        new = text
        for pat in PATTERNS:
            new = pat.sub(lambda m: m.group(1) + m.group(2) + BRAND_SVG, new)
        if new != text:
            page.write_text(new, encoding="utf-8")
            changed.append(page)
    for p in changed:
        print("[written] %s" % p.relative_to(ROOT))
    print("同步完成：改 %d 页。" % len(changed))
    return 0


def check() -> int:
    todo, ok = scan()
    if ok:
        print("[ok] %d 页已是同一图形" % len(ok))
    for page, svg in todo:
        print("[drift] %s\n        当前：%s" % (page.relative_to(ROOT), _norm(svg)[:120]))
    if todo:
        print("有 %d 页图形不一致：跑一次 `python scripts/brand_icon_sync.py` 再提交。" % len(todo))
        return 2
    return 0


def draw_icon(size: int = 256) -> "object":
    """按 BRAND_SVG 的几何重画 favicon（同一份 24 网格坐标，只换缩放与底色）。

    圆角影像框 + 经纬交叉线 + 中心镜头点，与侧栏在 21px 下看到的层次一致。
    """
    from PIL import Image, ImageDraw

    k = size / 24.0                       # 24 网格 → 像素
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    def px(v: float) -> float:
        return v * k

    r = int(round(px(2.4)))
    d.rounded_rectangle([0, 0, size - 1, size - 1], radius=r, fill=(21, 22, 27, 255))
    d.rounded_rectangle([0, 0, size - 1, size - 1], radius=r,
                        outline=(255, 255, 255, 40), width=max(1, int(round(px(0.12)))))

    # 外框：圆角矩形描边（3.2,3.2 → 20.8,20.8，r=4.4，stroke 2）
    d.rounded_rectangle([px(3.2), px(3.2), px(20.8), px(20.8)], radius=px(4.4),
                        outline=(255, 255, 255, 255), width=max(1, int(round(px(2)))))
    # 经纬：两条交叉斜线（stroke 1.8, opacity .55 → alpha 140）
    d.line([px(7), px(17), px(17), px(7)], fill=(255, 255, 255, 140),
           width=max(1, int(round(px(1.8)))))
    d.line([px(7), px(7), px(17), px(17)], fill=(255, 255, 255, 140),
           width=max(1, int(round(px(1.8)))))
    # 中心镜头点：实心圆 r=2.5
    d.ellipse([px(9.5), px(9.5), px(14.5), px(14.5)], fill=(255, 255, 255, 255))
    return img


def write_icon() -> int:
    img = draw_icon(256)
    ICON_PNG.parent.mkdir(parents=True, exist_ok=True)
    img.save(ICON_PNG)
    print("[icon] %s（256×256）" % ICON_PNG.relative_to(ROOT))
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="品牌图形单一来源同步")
    ap.add_argument("--check", action="store_true", help="只校验，不一致退出码 2")
    ap.add_argument("--icon", action="store_true", help="顺便按同一份几何重画 favicon")
    args = ap.parse_args(argv)

    code = check() if args.check else sync()
    if args.icon:
        write_icon()
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
