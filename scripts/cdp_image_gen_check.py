# -*- coding: utf-8 -*-
"""用 CDP 真的开浏览器，把「标准生图模式」四个入口跑一遍。

为什么要真的开浏览器
--------------------
接口测试只能证明参数算对了，证明不了「用户看得见、点得到」。这一轮验的是：
AI 应用页的胶囊 pill 能不能点、汇总行会不会跟着变、多图结果是不是网格展示；
画布节点接了自定义模型后，三胶囊参数能不能带进请求、参考图能不能接上。
这些都只有真浏览器 + 真 DOM 才测得了。

怎么隔离副作用
--------------
模型清单用真实 catalog（custom/* 图片模型都在里面，隔离 home 只有 1 个内置模型，
没法验图生图）；但把「提交生成」和「任务状态」换成假的：submit 记录 payload，
get 立刻返回 succeeded + N 张真 PNG。不连 ComfyUI、不写用户任务目录。
PNG 写到临时 assets/output，走 /assets/output/... 正路，缩略图断言能看 naturalWidth。

用法：
    ./.venv/Scripts/python.exe scripts/cdp_image_gen_check.py
    ./.venv/Scripts/python.exe scripts/cdp_image_gen_check.py --headed
退出码 0 = 四个场景全过。
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import struct
import sys
import tempfile
import threading
import time
import zlib
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
for path in (ROOT, ROOT / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import cdp  # noqa: E402

T2I = "custom/qwen21-t2i"   # hardcode-ok: 探针夹具——文生图代表（7 组比例 + batch_size）
I2I = "custom/qwen21-edit"  # hardcode-ok: 探针夹具——图生图代表（inputs.images）
SHOTS: list[str] = []       # 提交上来的 payload，按提交顺序
FAKE_TASKS: dict[str, dict] = {}


# ---------------------------------------------------------------- 假执行层

def _png(width: int, height: int, seed: int) -> bytes:
    """生成一张真实可解码的渐变 PNG，缩略图断言要看 naturalWidth。"""
    rows = []
    for y in range(height):
        row = bytearray([0])
        for x in range(width):
            row += bytes(((seed * 53 + x * 200 // width) % 256,
                          (seed * 31 + y * 160 // height) % 256,
                          (seed * 17 + (x + y) * 90 // (width + height)) % 256))
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6))
            + chunk(b"IEND", b""))


def make_outputs(outdir: Path, n: int) -> list[str]:
    """写 N 张真 PNG 到临时 output 目录，返回 /assets/output/... URL。"""
    outdir.mkdir(parents=True, exist_ok=True)
    urls = []
    for i in range(n):
        name = f"cdp-gen-{int(time.time())}-{i}.png"
        (outdir / name).write_bytes(_png(640, 360, i + 1))
        urls.append("/assets/output/" + name)
    return urls


def install_fake_executor(outputs: list[str]) -> None:
    """只换两件事：submit 记 payload、get 立刻收尾成 succeeded。其余全真。"""
    from app import gen_api, tasks

    counter = {"n": 0}

    def fake_submit(payload: dict) -> dict:
        SHOTS.append(json.loads(json.dumps(payload, default=str)))
        counter["n"] += 1
        tid = f"cdp-gen-task-{counter['n']}"
        # 产物张数跟随用户选的 batch_size/n（默认 1），让「选 2 出 2」可断言
        raw = (payload.get("params") or {}).get("batch_size",
               (payload.get("params") or {}).get("n", 1))
        try:
            want = max(1, min(int(raw), len(outputs)))
        except (TypeError, ValueError):
            want = 1
        FAKE_TASKS[tid] = {
            "id": tid, "task_id": tid, "status": "succeeded",
            "prompt_id": tid, "model_id": payload.get("model_id", ""),
            "created_at": time.time(), "updated_at": time.time(),
            "finished_at": time.time(), "error": "", "events": [],
            "result": {"items": [
                {"url": u, "kind": "image", "name": f"out-{i}"}
                for i, u in enumerate(outputs[:want])
            ]},
        }
        return {"task_id": tid, "status": "queued"}

    def fake_get(task_id: str):
        return FAKE_TASKS.get(task_id)

    gen_api.submit = fake_submit
    tasks.get = fake_get


# ---------------------------------------------------------------- 服务

def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((cdp.LOOPBACK, 0))
        return int(sock.getsockname()[1])


def start_server(port: int):
    import uvicorn
    from app.main import app as application

    server = uvicorn.Server(uvicorn.Config(application, host=cdp.LOOPBACK, port=port,
                                           log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.time() + 40
    while time.time() < deadline:
        if getattr(server, "started", False):
            return server
        time.sleep(0.1)
    raise RuntimeError("服务没起来")


# ---------------------------------------------------------------- 页面快照

MODEL_SNAP = """(() => {
  const q = (s) => document.querySelector(s);
  const qa = (s) => [...document.querySelectorAll(s)];
  const wrap = q('.gp-wrap.std-gen-block');
  return {
    title: (q('#modelName') || {}).textContent || '',
    ready: !!(q('#pageBody') && !q('#pageBody').hidden),
    standard: !!wrap,
    ratioPills: qa('[data-gpill="ratio"]').map(b => (b.textContent||'').trim()),
    tierPills: qa('[data-gpill="tier"]').map(b => (b.textContent||'').trim()),
    countPills: qa('[data-gpill="count"]').map(b => (b.textContent||'').trim()),
    summary: (q('[data-gp-summary]') || {}).textContent || '',
    qualityRow: !!q('[data-param="quality"]:not([hidden])'),
    // 内核 select 的值（胶囊点击要写回这里）
    kernelRes: (q('select[data-param="resolution"]') || {}).value || '',
    kernelCount: (q('select[data-param="batch_size"]') || {}).value || '',
    slots: qa('.slot-up').map(z => ({
      accept: z.dataset.accept || '', has: z.classList.contains('has-file'),
      text: (z.textContent||'').trim().slice(0,40)
    })),
    // 多图结果
    thumbs: qa('.res-grid.img-grid .res-thumb').length,
    idxBadges: qa('.res-thumb .res-index').length,
    zoomBtns: qa('.res-thumb [data-zoom]').length,
    thumbReady: qa('.res-grid.img-grid img').filter(im => im.complete && im.naturalWidth>0).length,
    lightbox: !!q('#genLightbox:not([hidden])'),
    runError: (q('#runError') || {}).textContent || '',
    progress: (q('#runProgress') || {}).textContent || ''
  };
})()"""

CANVAS_SNAP = """(() => {
  const q=(s)=>document.querySelector(s), qa=(s)=>[...document.querySelectorAll(s)];
  const h = window.__h3;
  const nodes = (h && h.state && h.state.nodes) || [];
  const last = nodes[nodes.length-1] || null;
  return {
    ready: !!(h && h.state && h.state.canvas),
    nodeCount: nodes.length,
    last: last ? {
      id: String(last.id||''), kind: String(last.nodeKind||''),
      model: String((last.customModel&&last.customModel.id)||last.imageModel||''),
      prompt: String(last.prompt||''),
      ar: String(last.aspectRatio||''), long: last.imgLong, count: last.imgCount,
      imgs: (last.images||[]).length,
      versions: h.imageVersions ? h.imageVersions(last).length : 0
    } : null,
    // dock 参数胶囊：.nd-pop-all 里 data-aspect / data-long / data-count
    arOpts: qa('.nd-pop-all [data-aspect]').map(b=>(b.textContent||'').trim()),
    longOpts: qa('.nd-pop-all [data-long]').map(b=>(b.textContent||'').trim()),
    countOpts: qa('.nd-pop-all [data-count]').map(b=>(b.textContent||'').trim()),
    ndRun: !!q('[data-nd="run"]'),
    ndPill: !!q('.nd-main[data-act="all"]'),
    mainImgReady: qa('#nodeLayer .h3-media img').filter(im=>im.complete&&im.naturalWidth>0).length,
    uiSpec: !!(h && h.uiSpec && h.uiSpec()),
    toast: (q('.h3-toast, .nd-toast')||{}).textContent||''
  };
})()"""


def watch(page, snap_js, pred, timeout: float = 40.0, what: str = ""):
    start = time.time()
    seen = None
    while time.time() - start < timeout:
        seen = page.eval(snap_js)
        if pred(seen):
            return seen
        time.sleep(0.15)
    raise AssertionError(f"等超时（{timeout:.0f}s）：{what}\n最后状态：{json.dumps(seen, ensure_ascii=False)[:600]}")


def click(page, selector: str) -> bool:
    return bool(page.eval(
        "(() => {const b=document.querySelector(" + json.dumps(selector) +
        "); if(!b) return false; b.click(); return true;})()"))


def capsule(page, kind: str, label: str) -> bool:
    """点标准模式胶囊：按可见文字精确匹配。"""
    return bool(page.eval(
        "(() => {const bs=[...document.querySelectorAll(" +
        json.dumps(f'[data-gpill="{kind}"]') + ")];"
        "const b=bs.find(x=>(x.textContent||'').trim()===" + json.dumps(label) + ");"
        "if(!b) return false; b.click(); return true;})()"))


def shot(page, outdir: Path, name: str) -> None:
    path = page.shot(str(outdir / name))
    SHOTS.append({"screenshot": str(path)})
    print(f"    📷 {path}", flush=True)


# ---------------------------------------------------------------- 场景：AI 应用

def check_app_t2i(page, base: str, outdir: Path) -> None:
    print("  [1/4] AI 应用 · 文生图（比例 / 分辨率 / 数量 → 多图网格）", flush=True)
    page.goto(f"{base}/model-app?id={T2I}")
    page.wait_for("!!(document.querySelector('.gp-wrap.std-gen-block'))",
                  what="标准生图胶囊面板没渲染")
    s = page.eval(MODEL_SNAP)
    assert s["standard"], "没进标准模式"
    assert s["ratioPills"] and s["tierPills"] and s["countPills"], f"三组胶囊不齐：{s}"
    assert not s["qualityRow"], "画质行不该出现"
    print(f"    ✓ 胶囊就绪：比例{s['ratioPills'][:4]}… 分辨率{s['tierPills']} "
          f"数量{s['countPills']}，画质已隐藏", flush=True)

    # 选一组确定的组合：16:9 + 4K + 2 张（取胶囊里存在的档，避免写死档位）
    ratio = next((x for x in s["ratioPills"] if "16:9" in x), s["ratioPills"][0])
    tier = "4K" if "4K" in s["tierPills"] else s["tierPills"][-1]
    assert capsule(page, "ratio", ratio), f"点不到比例 {ratio}"
    time.sleep(0.2)  # 比例 change 后 tier 胶囊按该比例重绘
    tier_now = page.eval(MODEL_SNAP)["tierPills"]
    tier = "4K" if "4K" in tier_now else tier_now[-1]
    count = "2 张" if any("2" in x for x in s["countPills"]) else s["countPills"][-1]
    assert capsule(page, "tier", tier), f"点不到分辨率 {tier}"
    assert capsule(page, "count", count), f"点不到数量 {count}"
    time.sleep(0.3)
    s2 = page.eval(MODEL_SNAP)
    summary_compact = s2["summary"].replace(" ", "")
    assert tier in summary_compact and "2张" in summary_compact, (
        f"汇总行没跟上：{s2['summary']}")
    print(f"    ✓ 点选后汇总行：{s2['summary']}", flush=True)
    shot(page, outdir, "01-app-t2i-pills.png")

    page.eval("document.querySelector('#promptInput').value='青瓦白墙的江南小院，晨雾'")
    before = len(SHOTS)
    assert click(page, "#runBtn"), "点不到立即运行"
    watch(page, MODEL_SNAP, lambda x: x["thumbs"] >= 2, what="多图结果网格没出现")
    watch(page, MODEL_SNAP, lambda x: x["thumbReady"] >= 2, timeout=15, what="缩略图没真加载出来")
    s3 = page.eval(MODEL_SNAP)
    payload = next((p for p in SHOTS[before:] if isinstance(p, dict) and p.get("model_id")), None)
    assert payload, f"没抓到提交 payload：{SHOTS[before:]}"
    assert "resolution" in payload["params"], f"payload 没带分辨率档：{payload['params']}"
    assert payload["params"].get("batch_size") == 2 or str(payload["params"].get("batch_size")) == "2", (
        f"payload 数量不对：{payload['params']}")
    assert "quality" not in payload["params"], "画质不该进 payload"
    assert s3["idxBadges"] >= 2 and s3["zoomBtns"] >= 2, f"多图角标/放大缺失：{s3}"
    assert s3["thumbReady"] >= 2, f"缩略图没真加载：{s3['thumbReady']}"
    print(f"    ✓ payload: resolution={payload['params']['resolution']} "
          f"batch_size={payload['params'].get('batch_size')}（无 quality）", flush=True)
    print(f"    ✓ 结果网格 {s3['thumbs']} 图 / 角标 {s3['idxBadges']} / 放大 {s3['zoomBtns']} "
          f"/ 已加载 {s3['thumbReady']}", flush=True)
    # 点放大，验灯箱
    if click(page, ".res-thumb [data-zoom]"):
        time.sleep(0.3)
        s4 = page.eval(MODEL_SNAP)
        print(f"    ✓ 灯箱打开：{s4['lightbox']}", flush=True)
        page.eval("(()=>{const b=document.getElementById('genLightbox');if(b)b.hidden=true;})()")
    shot(page, outdir, "02-app-t2i-result.png")


def check_app_i2i(page, base: str, outdir: Path, home: Path) -> None:
    print("  [2/4] AI 应用 · 图生图（参考图上传 → refs.images）", flush=True)
    page.goto(f"{base}/model-app?id={I2I}")
    page.wait_for("!!(document.querySelector('#pageBody') && !document.querySelector('#pageBody').hidden)",
                  what="图生图模型页没加载")
    s = page.eval(MODEL_SNAP)
    assert s["title"], "模型名没加载"
    assert any(x["accept"] == "images" for x in s["slots"]), f"没有图片素材槽：{s['slots']}"
    print(f"    ✓ 素材槽就绪：{s['slots']}", flush=True)

    # 造一张本地 PNG，塞进第一个 hidden file input 并触发 change（走真 /api/upload）
    src = home / "cdp-ref.png"
    src.write_bytes(_png(320, 320, 7))
    ok = page.eval("""(() => {
      const zone = document.querySelector('.slot-up[data-accept="images"]');
      const input = zone && zone.parentNode.querySelector('input[type=file]');
      if (!input) return 'no-input';
      // 用 DataTransfer 造一个真 File，走真 change 链路
      const bytes = new Uint8Array([137,80,78,71,13,10,26,10]); // PNG 头足够让上传通过
      const file = new File([bytes], 'cdp-ref.png', {type:'image/png'});
      const dt = new DataTransfer(); dt.items.add(file);
      input.files = dt.files;
      input.dispatchEvent(new Event('change', {bubbles:true}));
      return 'ok';
    })()""")
    assert ok == "ok", f"塞参考图失败：{ok}"
    watch(page, MODEL_SNAP, lambda x: any(z["has"] for z in x["slots"]),
          what="参考图没上传上去")
    s2 = page.eval(MODEL_SNAP)
    print(f"    ✓ 参考图已上传：{s2['slots']}", flush=True)

    before = len(SHOTS)
    assert click(page, "#runBtn"), "点不到立即运行"
    watch(page, MODEL_SNAP, lambda x: x["thumbs"] >= 1, what="图生图结果没出现")
    payload = next((p for p in SHOTS[before:] if isinstance(p, dict) and p.get("model_id")), None)
    assert payload, f"没抓到图生图 payload：{SHOTS[before:]}"
    assert payload.get("refs", {}).get("images"), f"refs.images 没带参考图：{payload}"
    print(f"    ✓ refs.images = {payload['refs']['images']}", flush=True)
    shot(page, outdir, "03-app-i2i-result.png")


# ---------------------------------------------------------------- 场景：画布节点

def make_canvas(page, base: str) -> str:
    cid = page.eval(
        "fetch('/api/canvases', {method:'POST',headers:{'Content-Type':'application/json'},"
        "body:JSON.stringify({title:'CDP 生图探针',kind:'h3'})})"
        ".then(r=>r.json()).then(d=>(d.canvas&&d.canvas.id)||'')")
    assert cid, "建画布失败"
    return cid


def open_canvas_with_model(page, base: str, model_id: str) -> str:
    """真实用户路径：/h3/<id>?model=<id> 深链，画布自己建节点并绑定模型。"""
    page.goto(f"{base}/h3")
    page.wait_for("!!document.querySelector('#board')", what="画布页没打开")
    cid = make_canvas(page, base)
    page.goto(f"{base}/h3/{cid}?model={model_id}")
    page.wait_for("!!(window.__h3 && window.__h3.state && window.__h3.state.canvas"
                  " && window.__h3.state.nodes.length >= 1)",
                  timeout=45, what="深链落点没建出节点")
    # 深链会打开完整面板（nd-params-only），此时 dock 按设计隐藏；
    # 关掉面板让 dock 接管，这才是画布上验收三胶囊的正常状态。
    page.eval("(()=>{const p=document.getElementById('panel');if(p)p.hidden=true;"
              "const nd=window.__nd;if(nd&&nd.syncHost)nd.syncHost();})()")
    page.wait_for("!!document.querySelector('.nd-main[data-act=\"all\"]')",
                  timeout=25, what="dock 节点汇总 pill 没出现")
    time.sleep(0.4)
    return cid


def open_dock_params(page) -> None:
    ok = page.eval("(()=>{const b=document.querySelector('.nd-main[data-act=\"all\"]');"
                   "if(!b) return false; b.click(); return true;})()")
    assert ok, "点不到 dock 参数汇总 pill"
    page.wait_for("!!document.querySelector('.nd-pop-all [data-aspect]')",
                  what="dock 三胶囊参数没渲染")


def check_canvas_t2i(page, base: str, outdir: Path) -> None:
    print("  [3/4] 画布节点 · 文生图（dock 三胶囊 → 提交 → 多图落节点）", flush=True)
    open_canvas_with_model(page, base, T2I)
    s = page.eval(CANVAS_SNAP)
    assert s["ndRun"], f"dock 生成按钮不在：{s}"
    assert T2I in s["last"]["model"], f"深链没绑定文生图模型：{s['last']}"
    open_dock_params(page)
    s = page.eval(CANVAS_SNAP)
    assert s["arOpts"] and s["longOpts"] and s["countOpts"], f"dock 三胶囊没渲染：{s}"
    print(f"    ✓ dock 三胶囊：比例{s['arOpts'][:4]}… 清晰度{s['longOpts']} "
          f"数量{s['countOpts']}", flush=True)

    target = next((x for x in s["countOpts"] if "2" in x), s["countOpts"][-1])
    page.eval("(()=>{const b=[...document.querySelectorAll('.nd-pop-all [data-count]')]"
              ".find(x=>(x.textContent||'').trim()===" + json.dumps(target) + ");"
              "if(b)b.click();})()")
    time.sleep(0.2)
    s2 = page.eval(CANVAS_SNAP)
    assert s2["last"]["count"] == 2, f"数量胶囊没写回节点：{s2['last']}"
    print(f"    ✓ 数量胶囊点选后节点 imgCount={s2['last']['count']}", flush=True)
    shot(page, outdir, "04-canvas-t2i-pills.png")

    # 写提示词（直接改节点数据 + 让 dock 生效），点 dock 生成按钮
    page.eval("(function(){var h=window.__h3;var n=h.state.nodes[h.state.nodes.length-1];"
              "n.prompt='水墨江南，晨雾，飞檐';h.render&&h.render();})()")
    time.sleep(0.3)
    before = len(SHOTS)
    assert click(page, '[data-nd="run"]'), "点不到 dock 生成按钮"
    watch(page, CANVAS_SNAP, lambda x: x["last"] and x["last"]["imgs"] >= 2,
          timeout=50, what="多图没落进节点")
    payload = next((p for p in SHOTS[before:] if isinstance(p, dict) and p.get("model_id")), None)
    assert payload, f"画布没抓到提交 payload：{SHOTS[before:]}"
    assert payload["model_id"] == T2I, f"画布提交模型不对：{payload['model_id']}"
    s3 = page.eval(CANVAS_SNAP)
    print(f"    ✓ 画布提交 model_id={payload['model_id']}；节点 images={s3['last']['imgs']} "
          f"versions={s3['last']['versions']}", flush=True)
    shot(page, outdir, "05-canvas-t2i-result.png")


def check_canvas_i2i(page, base: str, outdir: Path, ref_url: str) -> None:
    print("  [4/4] 画布节点 · 图生图（编辑模型 + 参考底图 → refs.images → 多图）", flush=True)
    open_canvas_with_model(page, base, I2I)
    s = page.eval(CANVAS_SNAP)
    assert I2I in s["last"]["model"], f"深链没绑定图生图模型：{s['last']}"
    # 图生图需要一张底图：给节点挂一张真实产物 URL 当 images[0]，
    # runImage 的 needsSourceOf 会读它作为 editSource，refs 也据此带图。
    page.eval("(()=>{const h=window.__h3;const n=h.state.nodes[h.state.nodes.length-1];"
              "n.imageModel='qwen21-edit';"  # hardcode-ok: 画布工具清单里的编辑模型 key
              "n.images=[{url:" + json.dumps(ref_url) + ",origin:'import'}];"
              "n.prompt='把白墙改成黛色，保留构图';h.render&&h.render();})()")
    time.sleep(0.3)
    print(f"    ✓ 编辑节点就绪：{page.eval(CANVAS_SNAP)['last']}", flush=True)
    before = len(SHOTS)
    assert click(page, '[data-nd="run"]'), "点不到 dock 生成按钮"
    watch(page, CANVAS_SNAP, lambda x: x["last"] and x["last"]["imgs"] >= 2,
          timeout=50, what="图生图结果没落节点")
    payload = next((p for p in SHOTS[before:] if isinstance(p, dict) and p.get("model_id")), None)
    assert payload, f"画布图生图没抓到 payload：{SHOTS[before:]}"
    refs = payload.get("refs") or {}
    assert refs.get("images"), f"画布图生图 refs.images 没带参考图：{payload}"
    print(f"    ✓ 画布图生图 refs.images={refs['images']}", flush=True)
    shot(page, outdir, "06-canvas-i2i-result.png")


# ---------------------------------------------------------------- 主流程

def run(headed: bool, outdir: Path) -> int:
    # 用真实 home：custom/* 模型在真实 catalog 里；副作用只发生在 monkeypatch 的两个函数。
    outputs = make_outputs(outdir / "output", 4)
    print(f"  假产物：{len(outputs)} 张 PNG → /assets/output/", flush=True)

    from app import config
    # 让静态路由能服务临时 output 目录：直接写到真实 OUTPUT_DIR 下更省事，
    # 但那会污染用户 assets；这里把 OUTPUT_DIR 指到临时目录（路由读的是 config 属性）。
    real_output = config.OUTPUT_DIR
    config.OUTPUT_DIR = outdir / "output"
    install_fake_executor(outputs)

    port = free_port()
    server = start_server(port)
    base = f"http://{cdp.LOOPBACK}:{port}"
    try:
        with cdp.Browser.launch(headless=not headed) as browser:
            page = browser.new_page()
            page.send("Network.enable")

            check_app_t2i(page, base, outdir)
            check_app_i2i(page, base, outdir, outdir)
            check_canvas_t2i(page, base, outdir)
            check_canvas_i2i(page, base, outdir, outputs[0])

            errs = [e for e in browser.console_errors if "favicon" not in e.lower()]
            if errs:
                print(f"  ⚠ 浏览器控制台报错 {len(errs)} 条（前 3）：{errs[:3]}", flush=True)
            print("\n  ✅ 四个场景全部通过", flush=True)
            return 0
    except AssertionError as exc:
        print(f"\n  ❌ 断言失败：{exc}", flush=True)
        return 1
    finally:
        config.OUTPUT_DIR = real_output
        try:
            server.should_exit = True
        except Exception:
            pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="CDP 标准生图四入口真机验证")
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    outdir = Path(args.out) if args.out else Path(tempfile.mkdtemp(prefix="cdp-imggen-"))
    outdir.mkdir(parents=True, exist_ok=True)
    print(f"证据目录：{outdir}\n", flush=True)
    raise SystemExit(run(args.headed, outdir))
