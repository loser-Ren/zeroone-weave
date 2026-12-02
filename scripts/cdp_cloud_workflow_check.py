# -*- coding: utf-8 -*-
"""用 CDP 开真浏览器，在画布上把每条生成工作流都跑一遍（可指定执行渠道）。

为什么要在画布上跑，而不是直接 curl /api/gen/tasks
--------------------------------------------------
接口通不等于画布能用：节点的模型字段、底图取值、参考素材连线、批量/放大这些
分支只在 `runImage` / `runVideo` 里，直连接口一条都覆盖不到。用户口径是
「本机 cdp 用画布触发」——所以这里真开浏览器、真建节点、真点生成按钮。

怎么隔离副作用
--------------
在**新的临时画布**上跑，跑完保留这张画布（里面有每次的结果与失败原因，可人工复核），
不碰用户已有画布。

用法：
    ./.venv/Scripts/python.exe scripts/cdp_cloud_workflow_check.py
    ./.venv/Scripts/python.exe scripts/cdp_cloud_workflow_check.py --channel ch-1 --only video
    ./.venv/Scripts/python.exe scripts/cdp_cloud_workflow_check.py --headed
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for path in (ROOT, ROOT / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import cdp  # noqa: E402

BASE = os.environ.get("SIMPLE_BASE") or "http://127.0.0.1:3200"
SOURCE_IMAGE = os.environ.get("TEST_SOURCE_IMAGE") or "/assets/output/comfy_1795843056_c33214e17d.png"
SOURCE_AUDIO = "/assets/input/adopt_20261116_223906_1.mp3"

PROMPT_IMAGE = "一只橘猫坐在木窗台上，午后暖光，写实摄影"
PROMPT_EDIT = "把画面改成黄昏暖光，保留主体与构图"
# 视频统一用一句「有正脸 + 有侧光 + 有推镜」的画面当探针：正脸验多参考一致性，
# 嘴部验对口型，侧光验光影层次，推镜验时序一致。别放烟雾、雨雪这类持续飘散的
# 高动态元素——它们会盖住帧间差异，横向比模板时看不出真实差别。
PROMPT_VIDEO = os.environ.get("TEST_PROMPT_VIDEO") or (
    "一位穿深灰毛衣的年轻女子坐在木窗前低头翻书，午后侧光勾出侧脸轮廓，镜头缓慢推近"
)

# kind: image / video；key 是画布选模型用的短名（custom/x → x）；refs 要接的上游素材
PLAN = [   # hardcode-ok: 探针夹具——这份表就是「要跑哪几条工具 + 各自喂什么素材」，不是产品目录
    # ---- 图片（文生图） ----
    {"id": "custom/qwen21-t2i", "kind": "image", "key": "qwen21-t2i", "prompt": PROMPT_IMAGE},
    {"id": "custom/moss-t2i", "kind": "image", "key": "moss-t2i", "prompt": PROMPT_IMAGE},
    {"id": "custom/krea2-2", "kind": "image", "key": "krea2-2", "prompt": PROMPT_IMAGE},
    {"id": "custom/krea2-character", "kind": "image", "key": "krea2-character", "prompt": PROMPT_IMAGE},
    {"id": "custom/krea2-scene", "kind": "image", "key": "krea2-scene", "prompt": PROMPT_IMAGE},
    {"id": "custom/mj-krea2", "kind": "image", "key": "mj-krea2", "prompt": PROMPT_IMAGE},
    {"id": "builtin/qwen21-turbo-t2i", "kind": "image", "key": "qwen21-turbo-t2i", "prompt": PROMPT_IMAGE},
    # builtin/moss-t2i 与 custom/moss-t2i 在画布上的短名都是 `moss-t2i`，
    # 选模型时只能命中先到的那一条（IMAGE_MODELS 去重），所以这里不重复跑；
    # 报告里用 resolved.model 说明究竟是哪条在跑。
    # ---- 图片（要底图） ----
    {"id": "custom/qwen21-edit", "kind": "image", "key": "qwen21-edit", "prompt": PROMPT_EDIT,
     "refs": {"images": 1}},
    {"id": "builtin/qwen21-turbo-edit", "kind": "image", "key": "qwen21-turbo-edit",
     "prompt": PROMPT_EDIT, "refs": {"images": 2}},
    {"id": "builtin/qwen21-turbo-inpaint", "kind": "image", "key": "qwen21-turbo-inpaint",
     "prompt": "把选中的产品换成苹果，保持原图光影", "refs": {"images": 1}},
    {"id": "builtin/qwen21-turbo-remove", "kind": "image", "key": "qwen21-turbo-remove",
     "prompt": "移除透明区域中的物体，无缝延展为背景", "refs": {"images": 1}},
    {"id": "builtin/qwen21-turbo-outpaint", "kind": "image", "key": "qwen21-turbo-outpaint",
     "prompt": "把画面自然向外延展，保持主体一致", "refs": {"images": 1}},
    # ---- 视频 ----
    {"id": "custom/h3-t2v", "kind": "video", "key": "custom/h3-t2v", "prompt": PROMPT_VIDEO,
     "refs": {"images": 2}},
    {"id": "custom/h3-flf2v", "kind": "video", "key": "custom/h3-flf2v", "prompt": PROMPT_VIDEO,
     "refs": {"images": 2}},
    {"id": "custom/h3-multiref", "kind": "video", "key": "custom/h3-multiref", "prompt": PROMPT_VIDEO,
     "refs": {"images": 2}},
    {"id": "custom/h3----api", "kind": "video", "key": "custom/h3----api", "prompt": PROMPT_VIDEO,
     "refs": {"images": 1}},
    {"id": "custom/pika-8", "kind": "video", "key": "custom/pika-8", "prompt": PROMPT_VIDEO,
     "refs": {"images": 1, "audios": 1}},
    {"id": "builtin/h3-lossless", "kind": "video", "key": "builtin/h3-lossless", "prompt": PROMPT_VIDEO,
     "refs": {"images": 1}},
    {"id": "builtin/h3-anchor", "kind": "video", "key": "builtin/h3-anchor", "prompt": PROMPT_VIDEO,
     "refs": {"images": 1, "videos": 1}},
    {"id": "builtin/h3-lipsync", "kind": "video", "key": "builtin/h3-lipsync", "prompt": PROMPT_VIDEO,
     "refs": {"images": 1, "audios": 1}},
    {"id": "builtin/h3-lipsync-anchor", "kind": "video", "key": "builtin/h3-lipsync-anchor",
     "prompt": PROMPT_VIDEO, "refs": {"images": 1, "audios": 1}, "anchor": True, "anchor_builtin": True},
    {"id": "builtin/h3-full-single", "kind": "video", "key": "builtin/h3-full-single",
     "prompt": PROMPT_VIDEO, "refs": {"images": 3}},
]

SRC_VIDEO = ""


def http_json(url: str, body: dict | None = None) -> dict:
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"},
                                 method="GET" if body is None else "POST")
    with urllib.request.urlopen(req, timeout=20) as res:
        return json.load(res)


def newest_video() -> str:
    hits = sorted((ROOT / "assets/output").glob("*.mp4"), key=lambda p: p.stat().st_mtime)
    return "/assets/output/" + hits[-1].name if hits else ""


def build_node(step: dict, x: int, y: int, channel: str) -> str:
    """在画布状态里建一个真节点。

    不走 addXxxNodeAt 有两个原因：那两个函数按「现有节点数」推 id，测试里连着建
    十几个节点会撞号（撞号的两个节点共享连线，参考素材会串到别人身上）；另外它们
    会把面板打开，紧接着又被 dock 的接管收回，反而更难判定。
    这里按基线节点的字段结构自己拼一份，随后 `runImage` / `runVideo` 走的还是同一
    条链路（点的是坞的生成按钮）。
    """
    refs = step.get("refs") or {}
    seq = step["_seq"]
    node_id = "tst%d-%s" % (seq, step["kind"])
    if step["kind"] == "video":
        node = {
            "id": node_id, "type": "minimax", "nodeKind": "gen",
            "x": x, "y": y, "w": 430, "h": 266,
            "minimaxEngine": "comfyui", "workflow": step["id"],
            "duration": 3, "aspectRatio": "16:9", "megapixels": 0.4,
            "channelId": channel, "selectedSegmentId": "seg-" + node_id,
            "segments": [{"id": "seg-" + node_id, "start": 0, "duration": 3,
                          "prompt": step["prompt"], "aspectRatio": "16:9",
                          "megapixels": 0.4, "refs": [], "result": None,
                          "results": [], "trimIn": 0, "trimOut": 3}],
            "materials": [], "inputs": [], "running": False,
        }
    else:
        node = {
            "id": node_id, "type": "image", "nodeKind": "gen",
            "x": x, "y": y, "w": 332, "h": 244,
            "images": [], "prompt": step["prompt"],
            "imageModel": step["key"],
            "aspectRatio": "原图" if step.get("source") else "16:9",
            "imgLong": 0 if step.get("source") else 1024,
            "imgCount": 1, "channelId": channel,
            # 放大链路单独有一对工具（upscale-*），这里关掉，
            # 免得一个已成功的生成被放大步骤的失败拖成「生成失败」。
            "upscale": False,
        }
    js = f"""
    (() => {{
      const H = window.__h3;
      H.state.nodes.push({json.dumps(node, ensure_ascii=False)});
      H.state.selId = {json.dumps(node_id)};
      H.render();
      return {json.dumps(node_id)};
    }})()
    """
    return step["_page"].eval(js)


def wire_refs(page, gen_id: str, refs: dict, x: int, y: int) -> list[str]:
    """建素材节点并连线（图片 / 音频 / 视频按上游素材桶接）。"""
    made = []
    seq = 0
    for kind, count in refs.items():
        for _ in range(int(count)):
            seq += 1
            url = (SOURCE_AUDIO if kind == "audios"
                   else (SRC_VIDEO if kind == "videos" else SOURCE_IMAGE))
            js = f"""
            (() => {{
              const H = window.__h3;
              const id = 'src-' + {json.dumps(gen_id)} + '-' + {seq};
              const n = {{ id, type: 'output', nodeKind: 'asset',
                          x: {x}, y: {y + seq * 90}, w: 180, h: 110,
                          url: {json.dumps(url)}, name: {json.dumps(url.split('/')[-1])} }};
              H.state.nodes.push(n);
              H.state.connections.push({{ id: 'c-' + id, from: id, to: {json.dumps(gen_id)} }});
              H.render();
              return id;
            }})()
            """
            made.append(page.eval(js))
    return made


def snapshot(page, node_id: str) -> dict:
    js = f"""
    (() => {{
      const H = window.__h3;
      const n = H.nodeById({json.dumps(node_id)});
      if (!n) return {{ gone: true }};
      const t = document.getElementById('toast');
      const segs = n.segments || [];
      const segHit = segs.some(s => s && (s.result
                     || (Array.isArray(s.results) && s.results.length)
                     || (Array.isArray(s.images) && s.images.length)));
      return {{
        running: !!H.state.running[{json.dumps(node_id)}],
        err: String(n.runError || ''),
        imgs: (n.images || []).length,
        url: String(n.url || ''),
        seg: !!segHit,
        toast: String((t && t.classList.contains('err') && t.textContent) || '')
      }};
    }})()
    """
    return page.eval(js)


def trigger(page, node_id: str) -> bool:
    """点生成：走坞自己的 runHost（它内部就是「写 panelId + 点 #runBtn」，
    与用户点浮框「生成」同一条路径；直接 set panelId 会被下一次 syncPanelTakeover 收回）。"""
    js = f"""
    (() => {{
      const H = window.__h3;
      const n = H.nodeById({json.dumps(node_id)});
      if (!n) return false;
      H.state.selId = n.id;
      H.openPanel(n.id);
      if (window.__nd && window.__nd.runHost) window.__nd.runHost(n);
      else document.getElementById('runBtn').click();
      return true;
    }})()
    """
    return bool(page.eval(js))


def run_one(page, step: dict, channel: str, timeout: float) -> dict:
    step = dict(step, _page=page)
    x, y = step.get("_pos", (200, 200))
    t0 = time.time()
    node_id = build_node(step, x, y, channel)
    wired = wire_refs(page, node_id, step.get("refs") or {}, x - 240, y)
    if step.get("anchor"):
        # 段间接续类模板必须有「接续源视频」（context_video），画布上由补丁层从
        # node.anchor 取；这里挂上一段已存在的成片当接续源。
        page.eval(f"""
        (() => {{
          const n = window.__h3.nodeById({json.dumps(node_id)});
          n.anchor = {{ url: {json.dumps(SRC_VIDEO)}, name: {json.dumps(SRC_VIDEO.split('/')[-1])}, nodeId: '' }};
          if ({json.dumps(bool(step.get('anchor_builtin')))}) n.anchorBuiltin = true;
          return 1;
        }})()
        """)
    got = page.eval(f"""
      (() => {{
        const n = window.__h3.nodeById({json.dumps(node_id)});
        return {{ model: String(n.imageModel || ''), wf: String(n.workflow || '') }};
      }})()
    """)
    page.eval("(() => { const t=document.getElementById('toast'); if(t){t.textContent='';t.classList.remove('err','show');} return 1; })()")
    trigger(page, node_id)

    last: dict = {}
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(1.0)
        last = snapshot(page, node_id)
        if last.get("gone"):
            break
        if last.get("imgs") or last.get("url") or last.get("seg") or last.get("err") or last.get("toast"):
            break
        if not last.get("running") and time.time() - t0 > 20:
            # 20 秒既不 running 也没产物/报错：认为没触发起来，别空等到超时
            break
    ms = int((time.time() - t0) * 1000)
    ok = bool(last.get("imgs") or last.get("url") or last.get("seg"))
    err = (last.get("err") or last.get("toast") or "").strip()
    return {
        "model": step["id"], "kind": step["kind"], "node": node_id, "wired": wired,
        "resolved": got, "ok": ok, "error": err, "ms": ms,
        "images": last.get("imgs", 0), "video": bool(last.get("url") or last.get("seg")),
        "status": "ok" if ok else ("fail" if err else "no-run"),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", default="ch-1", help="节点钉的执行渠道 id（默认 ch-1 仙云宫）")
    ap.add_argument("--only", default="", choices=["", "image", "video"])
    ap.add_argument("--model", default="", help="只跑这些 model id，逗号分隔")
    ap.add_argument("--timeout", type=float, default=420.0, help="单条最长等待秒数")
    ap.add_argument("--base", default="", help="服务地址，默认 $SIMPLE_BASE 或 3200")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--out", default="")
    ap.add_argument("--src-video", default="",
                    help="锚点接续模板（h3-anchor）要接的那段源视频，默认取 assets/output 最新一条")
    args = ap.parse_args()

    global SRC_VIDEO, BASE
    if args.base:
        BASE = args.base.rstrip("/")
    SRC_VIDEO = args.src_video or os.environ.get("TEST_SRC_VIDEO") or newest_video()
    # 锚点模板的第一镜就是这段源视频，取错了整条片子看着就像「没换过提示词」。
    # 不静默兜底：明确打出来源，方便一眼看出是不是接了上一批的旧片。
    print("锚点源视频：%s%s" % (SRC_VIDEO or "(没有可接的片，锚点条目会跳过)",
                              "" if args.src_video or os.environ.get("TEST_SRC_VIDEO")
                              else "  ← 自动取的最新一条，注意别是上一批的片"))
    steps = [s for s in PLAN if (not args.only or s["kind"] == args.only)
             and (not args.model or s["id"] in args.model.split(","))]

    canvas = http_json(BASE + "/api/canvases",
                       {"title": "云渠道全工作流测试 " + time.strftime("%m-%d %H:%M"),
                        "icon": "🧪", "kind": "h3"})["canvas"]
    cid = canvas["id"]
    print("测试画布：%s  （%s）" % (cid, canvas.get("title")))
    print("渠道：%s   条目：%d" % (args.channel, len(steps)))

    rows = []
    with cdp.Browser.launch(headless=not args.headed) as browser:
        page = browser.new_page(viewport=(1600, 1000))
        page.goto("%s/h3/%s" % (BASE, cid))
        page.wait_for("!!window.__h3 && window.__h3.imageModels.length > 8", timeout=40)
        page.wait_for("!!document.getElementById('runBtn')", timeout=20)
        for i, step in enumerate(steps):
            col, row = i % 3, i // 3
            step["_pos"] = (260 + col * 520, 200 + row * 420)
            step["_seq"] = i + 1
            print("\n[%d/%d] %s" % (i + 1, len(steps), step["id"]))
            if step.get("refs", {}).get("videos") and not SRC_VIDEO:
                rows.append({"model": step["id"], "kind": step["kind"], "ok": False,
                             "status": "skip", "ms": 0, "images": 0, "video": False,
                             "error": "没有可接续的源视频（用 --src-video 指定）",
                             "resolved": {}, "wired": [], "canvas": cid})
                print("    skip   没有可接续的源视频（用 --src-video 指定）")
                continue
            try:
                res = run_one(page, step, args.channel, args.timeout)
            except Exception as exc:  # noqa: BLE001 - 单条异常不打断整轮
                res = {"model": step["id"], "kind": step["kind"], "ok": False,
                       "status": "error", "error": "%s: %s" % (type(exc).__name__, exc),
                       "ms": 0, "images": 0, "video": False, "resolved": {}, "wired": []}
            res["canvas"] = cid
            rows.append(res)
            print("    %-6s %6.1fs  imgs=%d  %s" % (res["status"], res["ms"] / 1000.0,
                                                    res["images"], res["error"][:160]))
        page.shot(str(ROOT / "data/tmp/wf_cloud_check.png"), full=False)

    ok = [r for r in rows if r["ok"]]
    print("\n===== 汇总：%d/%d 跑通 =====" % (len(ok), len(rows)))
    for r in rows:
        print("%-6s %-32s %6.1fs %s" % (r["status"], r["model"], r["ms"] / 1000.0,
                                        r["error"][:120]))
    out = Path(args.out) if args.out else ROOT / "data/tmp/wf_cloud_check.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"canvas": cid, "channel": args.channel, "rows": rows},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n报告：%s\n画布：%s/h3/%s" % (out, BASE, cid))
    return 0 if len(ok) == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
