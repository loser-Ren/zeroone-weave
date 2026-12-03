"""生成织影桌面壁纸（1920x1080）。

品牌图形与 scripts/brand_icon_sync.py 的 BRAND_SVG 同源：圆角影像框 +
经纬交叉斜线 + 中心镜头点。只依赖 Pillow，输出落 static/images/。
用法：.venv/Scripts/python.exe scripts/make_wallpaper.py
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "static" / "images" / "wallpaper-1920x1080.png"
W, H = 1920, 1080
ACCENT = (124, 196, 255)
WHITE = (234, 242, 255)


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    candidates = [
        r"C:\Windows\Fonts\msyhbd.ttc" if bold else r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\DejaVuSans.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


def background() -> Image.Image:
    img = Image.new("RGB", (W, H))
    px = img.load()
    top, bottom = (8, 13, 24), (18, 38, 72)
    for y in range(H):
        t = y / (H - 1)
        row = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        for x in range(W):
            px[x, y] = row
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse((1150, -260, 2050, 660), fill=(70, 140, 255, 58))
    gd.ellipse((-320, 620, 760, 1420), fill=(124, 196, 255, 38))
    glow = glow.filter(ImageFilter.GaussianBlur(120))
    return Image.alpha_composite(img.convert("RGBA"), glow)


def brand_mark(draw: ImageDraw.ImageDraw, cx: int, cy: int, size: int, alpha: int = 255) -> None:
    r = size // 2
    box = (cx - r, cy - r, cx + r, cy + r)
    draw.rounded_rectangle(box, radius=int(r * 0.34), outline=(*ACCENT, alpha), width=max(4, size // 26))
    d = int(size * 0.30)
    draw.line((cx - d, cy + d, cx + d, cy - d), fill=(*WHITE, int(alpha * 0.62)), width=max(3, size // 38))
    draw.line((cx - d, cy - d, cx + d, cy + d), fill=(*WHITE, int(alpha * 0.62)), width=max(3, size // 38))
    dr = max(6, size // 13)
    draw.ellipse((cx - dr, cy - dr, cx + dr, cy + dr), fill=(*ACCENT, alpha))


def film_strip(layer: Image.Image) -> None:
    d = ImageDraw.Draw(layer, "RGBA")
    x0, y0, x1, y1 = 1110, 350, 1750, 730
    d.rounded_rectangle((x0, y0, x1, y1), radius=28,
                        fill=(24, 42, 74, 118), outline=(*ACCENT, 92), width=3)
    for i in range(4):
        bx = x0 + 42 + i * 152
        d.rounded_rectangle((bx, y0 + 42, bx + 122, y1 - 42), radius=16,
                            fill=(40, 66, 108, 130), outline=(*ACCENT, 72), width=2)
        d.line((bx + 24, y1 - 78, bx + 98, y0 + 78), fill=(*WHITE, 40), width=2)
        d.line((bx + 24, y0 + 78, bx + 98, y1 - 78), fill=(*WHITE, 40), width=2)
        d.ellipse((bx + 51, (y0 + y1) // 2 - 7, bx + 65, (y0 + y1) // 2 + 7), fill=(*ACCENT, 210))
    # 四角细线，呼应「织」的经纬
    for x in (x0, x1):
        for y in (y0, y1):
            s = 22
            sx = 1 if x == x0 else -1
            sy = 1 if y == y0 else -1
            d.line((x, y, x + s * sx, y), fill=(*ACCENT, 150), width=2)
            d.line((x, y, x, y + s * sy), fill=(*ACCENT, 150), width=2)


def main() -> None:
    base = background()
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay, "RGBA")

    # 细网格：低对比度，只是"布纹"，不抢主体
    for x in range(0, W, 96):
        d.line((x, 0, x, H), fill=(124, 196, 255, 9), width=1)
    for y in range(0, H, 96):
        d.line((0, y, W, y), fill=(124, 196, 255, 9), width=1)

    film_strip(overlay)
    brand_mark(d, 300, 430, 240)

    d.text((445, 372), "织影", font=font(112, bold=True), fill=(*WHITE, 255))
    d.text((450, 516), "VidWeave", font=font(58), fill=(*ACCENT, 240))
    d.line((450, 612, 880, 612), fill=(*ACCENT, 110), width=2)
    d.text((452, 646), "开源的 AI 视频创作无限画布工作台", font=font(30), fill=(*WHITE, 205))
    d.text((452, 706), "Weave your frames into stories — by 零一", font=font(24), fill=(*ACCENT, 190))

    d.text((112, 948), "每一帧，都值得被连成故事。", font=font(26), fill=(*WHITE, 150))
    d.text((1662, 948), "1920 × 1080", font=font(22), fill=(*WHITE, 110))

    out = Image.alpha_composite(base, overlay).convert("RGB")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    out.save(OUT, optimize=True)
    print(f"saved: {OUT} ({OUT.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
