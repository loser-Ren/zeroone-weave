# -*- coding: utf-8 -*-
"""生成桌面壳图标：一根三段的声波放在圆角深绿底上。

用法（项目根目录）：
    .venv/Scripts/python.exe desktop/scripts/make_icons.py

产物：desktop/src-tauri/icons/{32x32,128x128,128x128@2x}.png 与 icon.ico
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "src-tauri" / "icons"
BG = (15, 110, 86, 255)      # teal 600
FG = (255, 255, 255, 255)

# 三段声波的相对高度（占边长比例）与统一宽度
BARS = (0.34, 0.52, 0.40)
BAR_W = 0.11


def render(size: int) -> Image.Image:
    scale = 4  # 先 4 倍画再缩小，避免小尺寸锯齿
    s = size * scale
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, s - 1, s - 1), radius=int(s * 0.22), fill=BG)

    w = s * BAR_W
    gap = s * 0.055
    total = len(BARS) * w + (len(BARS) - 1) * gap
    x = (s - total) / 2
    for h_ratio in BARS:
        h = s * h_ratio
        y = (s - h) / 2
        d.rounded_rectangle((x, y, x + w, y + h), radius=w / 2, fill=FG)
        x += w + gap

    return img.resize((size, size), Image.LANCZOS)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for size, name in ((32, "32x32.png"), (128, "128x128.png"), (256, "128x128@2x.png")):
        render(size).save(OUT / name)
        print("wrote", OUT / name)

    ico_sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    frames = [render(w) for w, _ in ico_sizes]
    frames[-1].save(OUT / "icon.ico", sizes=ico_sizes)
    print("wrote", OUT / "icon.ico")


if __name__ == "__main__":
    main()
