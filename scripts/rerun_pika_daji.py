"""用正确素材（妲己双人图 + 14.1s 原音频）重跑 Pika 音频驱动。

素材先经 /api/upload/ensure 传到 ComfyUI input，再按 custom/pika-8 的 vars 契约提交。
"""
import json
import os
import sys
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:3200"
# 提示词文件跟着数据根走，不写死本机路径：SIMPLE_HOME 换地方它也跟着换。
PROMPT_FILE = Path(os.getenv("PIKA_PROMPT_FILE")
                   or (Path(os.getenv("SIMPLE_HOME") or Path(__file__).resolve().parents[1])
                       / "assets" / "output" / "daji" / "_prompt.txt"))
IMG = "/assets/output/daji/daji_key_pair.png"
AUD = "/assets/output/daji/daji_drive_14s.mp3"
MODEL = "custom/pika-8"


def call(path, payload=None, method=None):
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode()
    req = urllib.request.Request(BASE + path, data=data,
                                 method=method or ("POST" if data else "GET"),
                                 headers={"Content-Type": "application/json"})
    with op.open(req, timeout=120) as r:
        return json.load(r)


def main() -> int:
    prompt = open(PROMPT_FILE, encoding="utf-8").read().strip()
    # 提示词里的 ** 是原工作流的 markdown 强调，模型不吃，去掉更干净
    prompt = prompt.replace("**", "")

    img = call("/api/upload/ensure", {"url": IMG})
    aud = call("/api/upload/ensure", {"url": AUD})
    img_name, aud_name = img.get("comfy_name"), aud.get("comfy_name")
    print("image ->", img_name)
    print("audio ->", aud_name, "| dur", aud.get("duration"))
    if not img_name or not aud_name:
        print("upload failed", img, aud)
        return 1

    seed = 20261116
    body = {
        "type": "comfy",
        "provider": "comfy-local",
        "model_id": MODEL,
        "client_id": "",
        "prompt": prompt,
        "params": {},
        "vars": {
            "seed": seed,
            "aspect_ratio": "16:9 (Widescreen)",
            "megapixels": 0.71,
            "prompt": prompt,
            "ref_image_1": img_name,
            "ref_audio_1": aud_name,
        },
        "ui_options": {
            "seed": seed,
            "aspect_ratio": "16:9 (Widescreen)",
            "megapixels": 0.71,
        },
        "output_route": "",
        "workflow_json": "imported/音频驱动口型-Pika.json",
        "snapshot": {
            "canvas_id": "5ba08333e5414eb29aea4cb711ba7436",
            "node_id": "H3-PIKA",
            "segment_id": "seg_PIKA",
            "label": "H3-PIKA · 妲己双人 · 原音频",
            "seed": seed,
        },
    }
    out = call("/api/gen/tasks", body)
    print("task:", json.dumps(out, ensure_ascii=False)[:400])
    return 0


if __name__ == "__main__":
    sys.exit(main())
