# -*- coding: utf-8 -*-
"""用 CDP 真的开一个浏览器，把「流水线执行面板」跑一遍。

为什么要在浏览器里点，而不是只调接口
------------------------------------
接口测试能证明「数据对不对」，证明不了「用户看不看得见」。上一轮真正的问题
恰恰出在看得见这一侧：执行跑起来了，屏幕上只有「执行中」三个字。要验的是
「逐字长出来」「确认卡真的拦住了」「收起之后画布顶栏还看得见」这些只有 DOM 才有的东西。

所以这个探针：
  1. 起一个**隔离**的服务（SIMPLE_HOME 指到临时目录，不碰用户数据）；
  2. 把模型换成一段假流（每 0.06 秒吐 14 个字），让过程真的是一段段来的；
  3. 用 CDP 打开 /h3，从面板自己的按钮「开跑」，中途点确认，最后截图；
  4. 断言过程流在增长、两类闸都拦住了、产物缩略图真的加载出来了。

假模型只替换执行器取模型与提交生成这两个动作，
状态机、过程流、落盘、轮询、DOM 全是真跑的。

用法：
    ./.venv/Scripts/python.exe scripts/cdp_pipeline_check.py
    ./.venv/Scripts/python.exe scripts/cdp_pipeline_check.py --headed   # 想亲眼看
退出码 0 表示全过；失败时打印门禁不通过的那一条。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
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

import cdp  # noqa: E402  （scripts/ 不是包，按目录直接引）

# 假模型的正文：故意写成有中文标点、有换行的样子，
# 这样「按字节切 UTF-8 会不会切碎汉字」这一条在浏览器里也能看出来。
FAKE_TEXT = (
    "【资产清单】\n"
    "人物：阿澈，三十岁上下，短外套，右眉有一道旧疤。\n"
    "道具：一台掉了漆的收音机，旋钮缺了一角。\n"
    "场景：临江的旧仓库，卷帘门半开，光从缝里斜进来。\n\n"
    "【构图】中景偏侧，人物在画左三分之一，收音机放在前景的木箱上。\n"
    "【光型】侧逆光，空气里有细尘，背景压暗两档。\n"
    "【声音】远处轮渡的低鸣，仓库里金属的余响。\n"
)

# hardcode-ok: 探针自己的测试夹具 —— 这两张表就是被测场景本身，不是产品里的档位/模型清单。
GATES = {
    "extract": {"when": "before", "note": "先定画幅和数量，再花钱",
                "groups": [{"key": "aspect", "label": "画幅", "multi": False,
                            "options": [{"value": "16:9", "label": "16:9 横屏"},
                                        {"value": "9:16", "label": "9:16 竖屏"}]},
                           {"key": "count", "label": "镜数", "multi": False,
                            "options": [{"value": "4", "label": "4 镜"},
                                        {"value": "8", "label": "8 镜"}]}]},
    "concept": {"when": "after", "note": "出图了，要不要留这张"},
}

# hardcode-ok: 同上，三步的 id 与能力写死是为了断言「第几步在哪儿停」。
STEPS = [
    {"id": "extract", "name": "提取资产", "capability": "text", "gate": GATES["extract"]},
    {"id": "storyboard", "name": "分镜拆解", "capability": "text"},
    {"id": "concept", "name": "概念图", "capability": "image",
     "params": {"model_id": "fake-image"}, "gate": GATES["concept"]},
]


# ---------------------------------------------------------------- 假模型

def install_fake_model(pipeline_runners) -> None:
    """把「取模型」和「提交生成」换成假货，其余一律真跑。"""
    async def fake_stream(agent, message, history=None, model="", context="", **_):
        for i in range(0, len(FAKE_TEXT), 14):
            yield FAKE_TEXT[i:i + 14]
            await asyncio.sleep(0.06)

    pipeline_runners.providers.stream = fake_stream
    pipeline_runners._pick_agent = lambda provider="", model="": (
        {"id": "cdp-fake", "name": "探针假模型", "enabled": True,
         "models": ["fake-1"], "native_tools": False}, "fake-1")

    class FakeTasks:
        """生成任务：前两次说在采样，第三次就出片。"""

        def __init__(self, url: str):
            self.url = url
            self.polls = 0

        def get(self, tid: str) -> dict:
            self.polls += 1
            if self.polls < 3:
                return {"id": tid, "status": "running",
                        "progress": {"percent": 0.3 * self.polls, "stage": "采样"}}
            return {"id": tid, "status": "succeeded",
                    "result": {"items": [{"url": self.url, "kind": "image",
                                          "name": "cdp-shot.png", "label": "镜头 1"}]}}

        def cancel(self, tid: str) -> dict:
            return {"ok": True}

        def progress_text(self, now: dict, progress: dict) -> str:
            pct = int(float((progress or {}).get("percent") or 0) * 100)
            return f"执行中 · {pct}%（{now.get('status')}）"

    image_url = write_sample_png()
    pipeline_runners.tasks = FakeTasks(image_url)
    pipeline_runners.gen_api = SimpleNamespace(
        submit=lambda payload: {"id": "cdp-task-1", "prompt": payload.get("prompt")})


def write_sample_png() -> str:
    """在输出目录放一张真实的渐变图，产物 URL 走 /assets/output/ 这条正路。

    用 1x1 占位图是不行的：缩略图断言要看 naturalWidth，占位图连「加载成功」
    和「加载失败」都分不出来。
    """
    from app import config

    width, height = 640, 360
    rows = []
    for y in range(height):
        row = bytearray([0])                      # 每行的 filter type
        for x in range(width):
            edge = 24 if (x < 6 or y < 6 or x >= width - 6 or y >= height - 6) else 0
            row += bytes((min(255, 40 + x * 200 // width + edge),
                          min(255, 90 + y * 120 // height + edge),
                          min(255, 160 - x * 90 // width + edge)))
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 6))
           + chunk(b"IEND", b""))
    target = Path(config.OUTPUT_DIR) / "cdp-shot.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(png)
    return "/assets/output/cdp-shot.png"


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
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 40
    while time.time() < deadline:
        if getattr(server, "started", False):
            return server
        time.sleep(0.1)
    raise RuntimeError("服务没起来")


# ---------------------------------------------------------------- 页面上的读法

SNAP_JS = """(() => {
  const el = (id) => document.getElementById(id);
  const panel = el('prp');
  const gate = el('prpGate');
  const steps = [...document.querySelectorAll('.prp-step')].map((li) => ({
    name: (li.querySelector('.prp-st-name') || {}).textContent || '',
    state: (li.className.match(/is-[a-z]+/g) || []).join(' '),
    tag: (li.querySelector('.prp-st-tag') || {}).textContent || ''
  }));
  const imgs = [...document.querySelectorAll('.prp-thumb img')].map((im) => ({
    src: im.getAttribute('src'), w: im.naturalWidth
  }));
  const live = el('prpLive');
  const rb = el('prpRunbar');
  const nodes = (window.__h3 && window.__h3.state && window.__h3.state.nodes) || [];
  const last = nodes[nodes.length - 1] || null;
  return {
    open: !!panel && !panel.hidden,
    runbar: !!rb && !rb.hidden,
    runbarText: rb ? (rb.innerText || '').replace(/\\s+/g, ' ').trim() : '',
    runbarState: rb ? String(rb.className || '') : '',
    nodes: nodes.length,
    lastNode: last ? {
      id: String(last.id || ''), type: String(last.type || ''),
      kind: String(last.nodeKind || ''),
      url: (last.images && last.images[0] && last.images[0].url) || ''
    } : null,
    /* 只数节点主图（.h3-media 里的那张）。早先写成 `#nodeLayer img`，
       会把节点内的其它小图标也算进去 —— 主图还是黑的，断言却是绿的。 */
    canvasImgs: [...document.querySelectorAll('#nodeLayer .h3-media img')]
      .filter((im) => im.naturalWidth > 0).length,
    mainImgReady: (() => {
      const im = document.querySelector('#nodeLayer .h3-media img');
      return !!im && im.complete && im.naturalWidth > 0;
    })(),
    nodeOnScreen: (() => {
      if (!last) return false;
      const v = (window.__h3.state.view) || { x: 0, y: 0, s: 1 };
      const board = document.getElementById('board');
      if (!board) return false;
      const x = Number(last.x || 0) * v.s + v.x;
      const y = Number(last.y || 0) * v.s + v.y;
      const w = Number(last.w || 332) * v.s;
      const h = Number(last.h || 244) * v.s;
      return x >= 0 && y >= 0 && x + w <= board.clientWidth && y + h <= board.clientHeight;
    })(),
    saveState: (el('saveState') || {}).textContent || '',
    meta: (el('prpMeta') || {}).textContent || '',
    bar: (el('prpBar') || {}).style.width || '',
    steps: steps,
    events: document.querySelectorAll('.prp-ev').length,
    deltas: document.querySelectorAll('.prp-delta').length,
    deltaChars: [...document.querySelectorAll('.prp-delta')]
      .reduce((n, p) => n + (p.textContent || '').length, 0),
    live: live ? (live.innerText || '').slice(-200) : '',
    gate: !!gate && !gate.hidden,
    gateText: gate && !gate.hidden ? (gate.innerText || '').slice(0, 300) : '',
    gateInput: gate && !gate.hidden
      ? ((gate.querySelector('textarea') || {}).value || '').length : 0,
    foot: [...document.querySelectorAll('#prpFoot [data-act]')]
      .map((b) => b.getAttribute('data-act')),
    thumbs: imgs
  };
})()"""


def click(page, selector: str, what: str) -> None:
    ok = page.eval("(() => { const b = document.querySelector("
                   f"{json.dumps(selector)}); if (!b) return false; b.click(); return true; }})()")
    if not ok:
        raise AssertionError(f"点不到「{what}」（{selector}）")


def canceled_requests(browser) -> list[str]:
    """浏览器主动掐掉的请求 URL。

    这些请求在服务端会以 `RuntimeError: No response returned` 的形式留一条堆栈 ——
    服务端只看到「客户端走了」，看不到「为什么走」。这里把两边对上。
    """
    names: dict[str, str] = {}
    canceled: set[str] = set()
    for event in browser.events:
        params = event.get("params") or {}
        if event["method"] == "Network.requestWillBeSent":
            names[params.get("requestId") or ""] = (params.get("request") or {}).get("url") or ""
        elif event["method"] == "Network.loadingFailed" and params.get("canceled"):
            canceled.add(params.get("requestId") or "")
    return [names[rid] for rid in canceled if names.get(rid)]


def watch(page, pred, timeout: float = 60.0, what: str = "", interval: float = 0.12):
    """一直采样面板状态，直到 pred 成立。返回 (命中的快照, 期间所有快照)。

    为什么不直接等 DOM 选择器：要验的恰恰是「字数在一段段涨」这种过程量，
    只看某个元素在不在，等于把「实时」这件事测成了「最终有」。
    """
    started = time.time()
    seen = []
    while time.time() - started < timeout:
        snap = page.eval(SNAP_JS)
        snap["t"] = round(time.time() - started, 2)
        seen.append(snap)
        if pred(snap):
            return snap, seen
        time.sleep(interval)
    tail = seen[-1] if seen else {}
    raise AssertionError(
        f"等超时（{timeout:.0f}s）：{what or '条件没成立'}\n"
        f"       最后状态：meta={tail.get('meta')!r} "
        f"events={tail.get('events')} deltas={tail.get('deltaChars')} "
        f"gate={tail.get('gate')} steps={[s['state'] for s in tail.get('steps', [])]}")


# ---------------------------------------------------------------- 主流程

def run(headed: bool, outdir: Path) -> int:
    home = tempfile.mkdtemp(prefix="cdp-home-")
    os.environ["SIMPLE_HOME"] = home
    os.environ.setdefault("SIMPLE_PORT", "0")

    from app import agent_pipelines, config
    from app import pipeline_runners as pru

    install_fake_model(pru)
    port = free_port()
    server = start_server(port)
    base = f"http://{cdp.LOOPBACK}:{port}"     # hardcode-ok: 探针连自己刚起的本机服务
    shots = []

    def note(text: str) -> None:
        print(f"  · {text}", flush=True)

    try:
        agent_pipelines.upsert_pipeline({
            "id": "cdp-demo", "name": "CDP 冒烟流程",
            "desc": "三步骤：文本 → 文本 → 图像，前后各一道闸",
            "steps": STEPS})

        with cdp.Browser.launch(headless=not headed) as browser:
            page = browser.new_page()
            # 记录网络：服务端偶发「No response returned」时要能对上是哪个请求被中断，
            # 只盯着 DOM 永远查不出来。
            page.send("Network.enable")
            page.goto(f"{base}/h3")
            page.wait_for("!!window.__runPanel", what="执行面板脚本没加载")
            note(f"页面打开：{page.eval('document.title')}")

            # `/h3` 不带 id 时画布根本不加载（h3-canvas.js 见到空 CANVAS_ID 就 return），
            # 所以先建一台画布、再按真实路由进来 —— 这也是用户实际进入画布的路径。
            canvas_id = page.eval(
                "fetch('/api/canvases', {method: 'POST', "
                "headers: {'Content-Type': 'application/json'}, "
                "body: JSON.stringify({title: 'CDP 探针画布', kind: 'h3'})})"
                ".then((r) => r.json()).then((d) => (d.canvas && d.canvas.id) || '')")
            assert canvas_id, "建探针画布失败"
            page.goto(f"{base}/h3/{canvas_id}")
            page.wait_for("!!(window.__h3 && window.__h3.state && window.__h3.state.canvas)",
                          what="画布没加载出来")
            note(f"进入画布 {canvas_id}")
            run_id = page.eval(
                "fetch('/api/pipeline-runs', {method: 'POST', "
                "headers: {'Content-Type': 'application/json'}, "
                "body: JSON.stringify({pipeline_id: 'cdp-demo', "
                f"canvas_id: {json.dumps(canvas_id)}, "
                "source: '探针剧本：江边仓库，一个人，一台收音机'})})"
                ".then((r) => r.json()).then((d) => d.run && d.run.id)")
            assert run_id, "建 run 失败"
            note(f"建了执行 {run_id}（画布 {canvas_id}）")

            page.eval(f"window.__runPanel.open({json.dumps(run_id)})")
            page.wait_for("document.querySelectorAll('.prp-step').length === 3",
                          what="步骤列表没渲染")
            first = page.eval(SNAP_JS)
            assert first["open"], "面板没打开"
            shots.append(page.shot(str(outdir / "01-open.png")))
            note(f"面板打开：{len(first['steps'])} 步，"
                 f"状态 {[s['state'] for s in first['steps']]}")

            click(page, "#prpFoot [data-act='resume']", "开跑")
            note("点了「开跑」")

            # ---- 闸在流之前：第一步设了「先确认参数」，在它放行之前不会有正文
            gate_before, _ = watch(page, lambda s: s["gate"] and "画幅" in s["gateText"],
                                   what="「先确认参数」闸没出现")
            shots.append(page.shot(str(outdir / "02-gate-before.png")))
            note(f"命中「先确认参数」闸：选项 {gate_before['gateText'].splitlines()[:4]}，"
                 f"底部按钮 {gate_before['foot']}")
            click(page, "#prpGate [data-act='approve']", "确认，开始跑")

            # ---- 过程必须是逐段长出来的
            stream, stream_seen = watch(page, lambda s: s["deltaChars"] > 120,
                                        what="过程流没有逐段长出来")
            shots.append(page.shot(str(outdir / "03-streaming.png")))
            note(f"过程流长到 {stream['deltaChars']} 字（采样 {len(stream_seen)} 次）")

            # ---- 收起 → 从画布顶栏条重新打开（必须在跑着的时候试，跑完闸就没了）
            click(page, "#prpMin", "收起")
            time.sleep(0.4)
            folded = page.eval(SNAP_JS)
            shots.append(page.shot(str(outdir / "04-folded.png")))
            note(f"收起后：面板 {folded['open']}，顶栏「{folded['runbarText']}」")

            click(page, "#prpRunbar", "顶栏执行条")
            replay, _ = watch(page, lambda s: s["open"] and s["events"] + s["deltas"] >= 3,
                              what="重开后没回放历史")
            note(f"重开回放：{replay['events']} 行事件 + {replay['deltaChars']} 字正文")

            # ---- 产物确认闸：图已经出了，等「留不留」
            gate_after, _ = watch(page, lambda s: s["gate"] and "出图了" in s["gateText"],
                                  what="「产物确认」闸没出现")
            shots.append(page.shot(str(outdir / "05-gate-after.png")))
            note(f"命中「产物确认」闸，预览 {gate_after['gateInput']} 字")
            click(page, "#prpGate [data-act='approve-result']", "用它，继续往下")

            final, _ = watch(page, lambda s: "完成" in s["meta"] and s["events"] > 10,
                             timeout=90, what="执行没走到完成")
            shots.append(page.shot(str(outdir / "06-done.png")))

            status = page.eval(f"fetch('/api/pipeline-runs/{run_id}')"
                               ".then((r) => r.json()).then((d) => d.status)")
            note(f"最终：run={status}，步骤 "
                 f"{[(s['name'], s['state'].strip()) for s in final['steps']]}")

            # 产物不进轮询（九步各带六千字会把一次轮询撑到几万字），点开才懒加载。
            clicked = page.eval(
                "(() => { const li = document.querySelector('.prp-step[data-step=\"concept\"]');"
                " if (!li) return false; li.click(); return true; })()")
            assert clicked, "点不开「概念图」那一步"
            thumbs, _ = watch(
                page, lambda s: s["thumbs"] and all(t["w"] for t in s["thumbs"]),
                timeout=20, what="产物缩略图没加载出来")
            shots.append(page.shot(str(outdir / "07-product.png")))
            note(f"点开「概念图」：{len(thumbs['thumbs'])} 张缩略图，"
                 f"实际宽 {[t['w'] for t in thumbs['thumbs']]}")
            product_url = thumbs["thumbs"][0]["src"]

            # ---- 放上画布：产物要真的变成画布上的一个节点，而不是只在面板里好看
            before_nodes = page.eval(
                "((window.__h3 && window.__h3.state && window.__h3.state.nodes) || []).length")
            click(page, "#prpSteps [data-act='to-canvas']", "放上画布")
            placed, _ = watch(page, lambda s: s["nodes"] == before_nodes + 1,
                              timeout=20, what="点「放上画布」后画布没有多出节点")
            note(f"放上画布：节点 {before_nodes} → {placed['nodes']}，"
                 f"新节点 {placed['lastNode']}")

            # 节点上的图走 `/api/media-preview` 缩略图服务 + `loading="lazy"`：
            # 节点刚插进 DOM 时这张图还在加载，立刻断言会把「正在加载」判成「没出来」。
            placed_img, _ = watch(page, lambda s: s["mainImgReady"], timeout=25,
                                  what="画布上的新节点一直没把主图加载出来")
            shots.append(page.shot(str(outdir / "08-on-canvas.png")))

            diag = page.eval("""(() => {
              const im = document.querySelector('#nodeLayer .h3-media img');
              if (!im) return { none: true };
              const r = im.getBoundingClientRect();
              const cs = getComputedStyle(im);
              let px = null;
              try {
                const cv = document.createElement('canvas');
                cv.width = 4; cv.height = 4;
                const cx = cv.getContext('2d');
                cx.drawImage(im, 0, 0, 4, 4);
                px = Array.from(cx.getImageData(0, 0, 4, 4).data.slice(0, 12));
              } catch (e) { px = 'ERR ' + e.message; }
              return { src: im.getAttribute('src'), w: im.naturalWidth, h: im.naturalHeight,
                       complete: im.complete, cls: im.className,
                       rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
                       parent: im.parentElement ? im.parentElement.className : '',
                       opacity: cs.opacity, visibility: cs.visibility, filter: cs.filter,
                       objectFit: cs.objectFit, zIndex: cs.zIndex, px: px };
            })()""")
            note(f"节点里的图：{diag}")
            if diag.get("src"):
                js = ("fetch(" + json.dumps(diag["src"]) + ").then(async (r) => "
                      "({status: r.status, type: r.headers.get('content-type'), "
                      "n: (await r.blob()).size}))")
                probe = page.eval(js)
                note(f"缩略图接口：{probe}")

            # 内存里有不算数：等它落进画布 JSON（前端 scheduleSave 是异步的）
            persisted = 0
            deadline = time.time() + 20
            while time.time() < deadline:
                persisted = page.eval(
                    f"fetch('/api/canvases/{canvas_id}').then((r) => r.json())"
                    ".then((d) => ((d.canvas && d.canvas.nodes) || []).length)")
                if persisted >= before_nodes + 1:
                    break
                time.sleep(0.3)
            note(f"画布落库：后端现在 {persisted} 个节点")

            chars = [snap["deltaChars"] for snap in stream_seen]

            # ---- 面板关掉、甚至整页刷新之后，画布上还得看得见这次执行。
            # 用户抱怨的正是这一点：过程只活在聊天里，画布上一刷新就什么都没有。
            page.goto(f"{base}/h3/{canvas_id}")
            after_reload, _ = watch(
                page, lambda s: s["runbar"] and s["nodes"] >= before_nodes + 1
                and s["mainImgReady"],
                timeout=25, what="刷新画布后执行条、新节点或图丢了")
            shots.append(page.shot(str(outdir / "09-reload.png")))
            note(f"刷新后：顶栏「{after_reload['runbarText']}」，"
                 f"{after_reload['nodes']} 个节点，画布上加载出的图 {after_reload['canvasImgs']} 张")

            problems = []
            if status != "done":
                problems.append(f"执行的最终状态是 {status}，不是 done")
            if len(final["steps"]) != 3:
                problems.append(f"步骤数 {len(final['steps'])}，应为 3")
            for step in final["steps"]:
                if "is-done" not in step["state"]:
                    problems.append(f"步骤「{step['name']}」没收尾：{step['state']}")

            # 过程必须是一段段长出来的：中间态的字数要出现「越长越多」的痕迹，
            # 而不是最后一步跳到全文（那样就是一次性砸出来的假过程）。
            grows = [c for c in chars if 0 < c < len(FAKE_TEXT)]
            if len(set(chars)) < 4:
                problems.append(f"过程流只变了 {len(set(chars))} 次，不像实时输出：{chars[:12]}")
            if not grows:
                problems.append("没抓到任何中间态正文（可能整段一次性写进来的）")
            if gate_after["gateInput"] < 50:
                problems.append(f"产物确认卡里的正文只有 {gate_after['gateInput']} 字，预览没带出来")
            if "resume" in gate_before["foot"]:
                problems.append(f"停在闸上时底部还有「继续跑」，和卡片里的确认按钮打架："
                                f"{gate_before['foot']}")
            if final["foot"] != ["close"]:
                problems.append(f"跑完之后底部还有多余动作：{final['foot']}")
            if not thumbs["thumbs"]:
                problems.append("点开产物那一步后没有缩略图")
            if folded["open"]:
                problems.append("收起之后面板没藏起来")
            if not folded["runbar"]:
                problems.append("面板收起后，画布顶栏没有执行条 —— 画布上等于没有任何痕迹")
            if "is-running" not in folded["runbarState"]:
                problems.append(f"执行中顶栏条没进入运行态：{folded['runbarState']}")
            if "完成" not in after_reload["runbarText"] and "is-done" not in after_reload["runbarState"]:
                problems.append(f"刷新画布后顶栏没留下「上次已完成」："
                                f"{after_reload['runbarText']!r} / {after_reload['runbarState']}")
            if replay["events"] + replay["deltas"] < 3:
                problems.append("重新打开没有回放历史")

            # 放上画布：新节点得是素材卡、带这次产物的 URL、画布上真渲染出来，而且落库
            node_info = placed.get("lastNode") or {}
            node_url = str(node_info.get("url") or "")
            if not node_info:
                problems.append("点「放上画布」后画布上没有新节点")
            else:
                if node_info.get("kind") != "asset":
                    problems.append(f"新节点不是素材卡：{node_info}")
                want = product_url.split("/")[-1].split("?")[0]
                if not want or want not in node_url:
                    problems.append(f"新节点带的不是这次产物：{node_url!r}（期望含 {want!r}）")
            if not placed_img["mainImgReady"]:
                problems.append("画布上的新节点没有把主图画出来（complete/像素都不对）")
            if not placed_img["nodeOnScreen"]:
                problems.append("新节点建在视口外 —— 画布上看起来什么都没发生")
            if placed_img["open"]:
                problems.append("放上画布后面板还挡在那儿，新节点只露出一个边")
            if persisted < before_nodes + 1:
                problems.append(f"新节点没落进画布 JSON：后端只有 {persisted} 个")
            if not after_reload["mainImgReady"]:
                problems.append("整页刷新后，画布上那张产物图没画出来")

            page_errors = [e for e in browser.console_errors
                           if "prp" in e or "pipeline" in e or "runPanel" in e]
            if page_errors:
                problems.append(f"面板相关的前端报错：{page_errors[:3]}")
            if browser.exceptions:
                problems.append(f"页面有未捕获异常：{browser.exceptions[:2]}")

            print()
            if problems:
                print("不通过：")
                for item in problems:
                    print(f"  ✗ {item}")
                print(f"\n截图：{outdir}")
                return 1

            print("通过：过程逐段增长、两道闸都拦住、顶栏条常驻、产物落成画布节点（刷新后仍在）")
            print(f"正文字数轨迹：{chars[:16]}")
            gone = canceled_requests(browser)
            if gone:
                kinds = sorted({url.split("?")[0] for url in gone})
                print(f"浏览器取消了 {len(gone)} 个请求（服务端会记一条 No response returned）：{kinds[:6]}")
            print(f"截图：{outdir}")
            for shot in shots:
                print(f"  {shot}")
            return 0

    finally:
        try:
            server.should_exit = True
        except Exception:                       # noqa: BLE001
            pass
        shutil.rmtree(home, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="CDP 驱动流水线执行面板跑一遍")
    parser.add_argument("--headed", action="store_true", help="显示浏览器窗口（默认无头）")
    parser.add_argument("--out", default="", help="截图目录（默认 data/tmp/cdp/<时间戳>）")
    args = parser.parse_args()
    outdir = Path(args.out) if args.out else \
        Path("data/tmp/cdp") / time.strftime("%m%d-%H%M%S")
    outdir.mkdir(parents=True, exist_ok=True)
    if not args.out:
        outdir = outdir.resolve()
    return run(args.headed, outdir)


if __name__ == "__main__":
    sys.exit(main())
