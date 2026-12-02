"""把错版成片回填成 H3-PIKA 的出片结果，让画布上这个节点直接显示成品。"""
import json
import sys
import time
import urllib.request

CANVAS = "5ba08333e5414eb29aea4cb711ba7436"
BASE = "http://127.0.0.1:3200"
URL = "/assets/output/comfy_1794844615_b9b2f40962.mp4"
SEED = 20261116
DUR = 14.375


def call(path, payload=None, method=None):
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode()
    req = urllib.request.Request(BASE + path, data=data,
                                 method=method or ("POST" if data else "GET"),
                                 headers={"Content-Type": "application/json"})
    with op.open(req, timeout=60) as r:
        return json.load(r)


def fill(canvas):
    for n in canvas["nodes"]:
        if n["id"] != "H3-PIKA":
            continue
        seg = (n.get("segments") or [{}])[0]
        entry = {
            "url": URL,
            "kind": "video",
            "createdAt": int(time.time() * 1000),
            "duration": DUR,
            "seed": SEED,
            "prompt": seg.get("prompt") or "",
        }
        seg["results"] = [entry]
        seg["result"] = {"url": URL, "kind": "video"}
        seg["lastSeed"] = SEED
        seg["lastRunSecs"] = 623
        seg["finalPicked"] = True
        n["runStatus"] = "done"
        n["running"] = False
        n["runError"] = ""
        n["inputs"] = ["asset_wrong_f03", "asset_daji_drv"]
        print("回填:", n["id"], "->", URL)
    return canvas


def main() -> int:
    for attempt in range(1, 4):
        canvas = call(f"/api/canvases/{CANVAS}")["canvas"]
        canvas = fill(canvas)
        call(f"/api/canvases/{CANVAS}",
             {"nodes": canvas["nodes"], "connections": canvas["connections"]}, method="PUT")
        time.sleep(3)
        check = call(f"/api/canvases/{CANVAS}")["canvas"]
        n = next(x for x in check["nodes"] if x["id"] == "H3-PIKA")
        seg = (n.get("segments") or [{}])[0]
        ok = (seg.get("result") or {}).get("url") == URL
        print(f"第 {attempt} 次写入 -> {'保住' if ok else '被覆盖'} | runStatus={n.get('runStatus')}")
        if ok:
            return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
