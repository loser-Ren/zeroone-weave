"""把「错误版本」的成片与关键帧作为素材节点放进画布（将错就错，留档可复用）。"""
import json
import sys
import urllib.request

CANVAS = "5ba08333e5414eb29aea4cb711ba7436"
BASE = "http://127.0.0.1:3200"

ITEMS = [
    # (id, title, url, kind, category, y, h)
    ("asset_wrong_v1", "错版成片 · 老诗人×生成女主 14.375s（seed 20261116）",
     "/assets/output/pika-wrong/wrong_v1.mp4", "video", "video", 2100, 211),
    ("asset_wrong_f03", "错版关键帧 · 03s 粉衣女主+白须老头",
     "/assets/output/pika-wrong/wrong_f03.png", "image", "character", 2400, 211),
    ("asset_wrong_f09", "错版关键帧 · 09s 双人近景",
     "/assets/output/pika-wrong/wrong_f09.png", "image", "character", 2700, 211),
]


def call(path, payload=None, method=None):
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode()
    req = urllib.request.Request(BASE + path, data=data,
                                 method=method or ("POST" if data else "GET"),
                                 headers={"Content-Type": "application/json"})
    with op.open(req, timeout=60) as r:
        return json.load(r)


def main() -> int:
    canvas = call(f"/api/canvases/{CANVAS}")["canvas"]
    nodes = canvas["nodes"]
    have = {n["id"] for n in nodes}

    added = []
    for nid, title, url, kind, category, y, h in ITEMS:
        if nid in have:
            continue
        added.append({
            "id": nid,
            "type": "output",
            "category": category,
            "x": 60,
            "y": y,
            "w": 332,
            "h": h,
            "title": title,
            "images": [{"url": url, "kind": kind, "name": title, "origin": "import"}],
            "_pending": [],
            "nodeKind": "asset",
            "versionsMigrated": True,
            "cardW": 332,
            "cardH": 187,
            "fitW": 332,
            "fitH": 187,
        })

    body = json.dumps({"nodes": nodes + added, "connections": canvas["connections"]},
                      ensure_ascii=False).encode()
    req = urllib.request.Request(f"{BASE}/api/canvases/{CANVAS}", data=body, method="PUT",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=60) as r:
        out = json.load(r)["canvas"]

    print("added:", len(added), "| nodes now:", len(out["nodes"]))
    for n in out["nodes"]:
        if n["id"].startswith("asset_wrong"):
            print(" ", n["id"], "->", n["images"][0]["url"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
