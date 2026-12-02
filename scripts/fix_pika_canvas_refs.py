"""修画布 H3-PIKA 的参考素材：从贺知章单人素材换成妲己双人图 + 原驱动音频。

原样保存回 /api/canvases/{id}（不带 base_updated_at，强制覆盖；服务端会自动存备份）。
"""
import json
import os
import sys
import urllib.request
from pathlib import Path

CANVAS = "5ba08333e5414eb29aea4cb711ba7436"
BASE = "http://127.0.0.1:3200"
# 提示词文件跟着数据根走，不写死本机路径：SIMPLE_HOME 换地方它也跟着换。
PROMPT_FILE = Path(os.getenv("PIKA_PROMPT_FILE")
                   or (Path(os.getenv("SIMPLE_HOME") or Path(__file__).resolve().parents[1])
                       / "assets" / "output" / "daji" / "_prompt.txt"))

KEY_NODE = "asset_daji_key"
DRV_NODE = "asset_daji_drv"


def _open(req):
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return op.open(req, timeout=60)


def main() -> int:
    with _open(f"{BASE}/api/canvases/{CANVAS}") as r:
        canvas = json.load(r)["canvas"]

    nodes = canvas["nodes"]
    by_id = {n["id"]: n for n in nodes}
    if "H3-PIKA" not in by_id:
        print("no H3-PIKA node")
        return 1

    prompt = open(PROMPT_FILE, encoding="utf-8").read().strip()

    tpl = dict(by_id["asset_key_dusk"])

    def asset(nid, title, url, kind, category, y):
        node = {
            "id": nid,
            "type": "output",
            "category": category,
            "x": 60,
            "y": y,
            "w": 332,
            "h": 211 if kind == "image" else 192,
            "title": title,
            "images": [{"url": url, "kind": kind, "name": title, "origin": "import"}],
            "_pending": [],
            "nodeKind": "asset",
            "versionsMigrated": True,
            "cardW": 332,
            "cardH": 187 if kind == "image" else 168,
            "fitW": 332,
            "fitH": 187 if kind == "image" else 168,
        }
        return node

    new_key = asset(KEY_NODE, "妲己 · 双人定妆（原工作流 image (11)）",
                    "/assets/output/daji/daji_key_pair.png", "image", "character", 1560)
    new_drv = asset(DRV_NODE, "驱动音频 · 14.106s（原工作流 mp3）",
                    "/assets/output/daji/daji_drive_14s.mp3", "audio", "audio", 1810)

    nodes = [n for n in nodes if n["id"] not in (KEY_NODE, DRV_NODE)]
    nodes += [new_key, new_drv]

    pika = by_id["H3-PIKA"]
    pika["x"], pika["y"] = 560, 1560
    for seg in (pika.get("segments") or []):
        seg["prompt"] = prompt
        seg["refs"] = []
        seg["results"] = []
        seg["result"] = None
        seg["lastSeed"] = 20261116
    pika["runStatus"] = "idle"

    conns = [c for c in canvas["connections"] if c.get("to") != "H3-PIKA"]
    conns += [
        {"id": "c_PIKA_key", "from": KEY_NODE, "to": "H3-PIKA"},
        {"id": "c_PIKA_drv", "from": DRV_NODE, "to": "H3-PIKA"},
    ]

    body = json.dumps({"nodes": nodes, "connections": conns}, ensure_ascii=False).encode()
    req = urllib.request.Request(f"{BASE}/api/canvases/{CANVAS}", data=body,
                                 method="PUT", headers={"Content-Type": "application/json"})
    with _open(req) as r:
        out = json.load(r)["canvas"]

    print("nodes:", len(out["nodes"]), "| conns:", len(out["connections"]))
    print("pika conns:", [c["from"] for c in out["connections"] if c.get("to") == "H3-PIKA"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
