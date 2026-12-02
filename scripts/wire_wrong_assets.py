"""把错版素材接到 H3-PIKA：两帧关键帧占参考图 1/2，错版成片占参考视频 1。

妲己定妆图断开但节点保留（槽位只有 2 个图位，随时可换回来）。
"""
import json
import sys
import urllib.request

CANVAS = "5ba08333e5414eb29aea4cb711ba7436"
BASE = "http://127.0.0.1:3200"
PIKA = "H3-PIKA"

# 顺序即槽位顺序：第一条 image 连线 = ref_image_1
WANT = [
    ("c_PIKA_img1", "asset_wrong_f03"),
    ("c_PIKA_img2", "asset_wrong_f09"),
    ("c_PIKA_vid1", "asset_wrong_v1"),
    ("c_PIKA_aud1", "asset_daji_drv"),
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
    ids = {n["id"] for n in canvas["nodes"]}
    missing = [src for _, src in WANT if src not in ids]
    if missing:
        print("节点不存在:", missing)
        return 1

    # 先摘掉 H3-PIKA 现有全部上游，再按 WANT 顺序重新挂
    conns = [c for c in canvas["connections"] if c.get("to") != PIKA]
    keep = [c for c in canvas["connections"] if c.get("to") == PIKA]
    print("摘掉:", [c.get("from") for c in keep])
    for cid, src in WANT:
        conns.append({"id": cid, "from": src, "to": PIKA})

    call(f"/api/canvases/{CANVAS}",
         {"nodes": canvas["nodes"], "connections": conns}, method="PUT")

    out = call(f"/api/canvases/{CANVAS}")["canvas"]
    now = [c for c in out["connections"] if c.get("to") == PIKA]
    print("H3-PIKA 上游:", [c["from"] for c in now])
    print("总连线:", len(out["connections"]), "| 节点:", len(out["nodes"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
