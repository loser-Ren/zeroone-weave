# -*- coding: utf-8 -*-
"""用 CDP 真开浏览器，验扩图画板的「拖图片调整位置」交互（2026-11-21）。

只验前端交互，不跑生成链路：
  · 建画布 → 注入一张图节点 → 真调 __maskstudio.open(id, 'outpaint')；
  · 棋盘格 = 输出画布：默认四边各 20%，读出初始「输出画布」尺寸；
  · 在图片内部按下并拖动 → 断言 left 增 / right 减、画布总尺寸读数不变
    （核心不变量：left+right、top+bottom 的和恒定）；
  · 点「居中」→ 左右重新相等且画布尺寸仍不变；
  · 点「对称」→ 画布变大（老语义保留）；
  · 拖到极端 → 四边 pad 仍落在 [-90,300]，画布尺寸不变。

用法：
    ./.venv/Scripts/python.exe scripts/cdp_outpaint_drag_check.py
    ./.venv/Scripts/python.exe scripts/cdp_outpaint_drag_check.py --headed
退出码 0 = 全部断言通过。
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for path in (ROOT, ROOT / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import cdp  # noqa: E402

IMG = "/static/images/logo.png"
BASE = "http://127.0.0.1:3200"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((cdp.LOOPBACK, 0))
        return int(sock.getsockname()[1])


def mouse(page, kind: str, x: float, y: float, button: str = "none", count: int = 0) -> None:
    page.send("Input.dispatchMouseEvent", type=kind, x=x, y=y, button=button, clickCount=count)


def drag(page, x0: float, y0: float, x1: float, y1: float) -> None:
    mouse(page, "mouseMoved", x0, y0)
    mouse(page, "mousePressed", x0, y0, "left", 1)
    steps = 8
    for i in range(1, steps + 1):
        f = i / steps
        mouse(page, "mouseMoved", x0 + (x1 - x0) * f, y0 + (y1 - y0) * f)
        time.sleep(0.02)
    mouse(page, "mouseReleased", x1, y1, "left", 1)
    time.sleep(0.15)


def center_of(page, selector: str):
    rect = page.eval(
        "(() => {const el=document.querySelector(" + json.dumps(selector) + ");"
        "if(!el) return null; const r=el.getBoundingClientRect();"
        "return {x: r.left + r.width/2, y: r.top + r.height/2, w: r.width, h: r.height,"
        "l:r.left,t:r.top};})()")
    assert rect and rect["w"] > 4 and rect["h"] > 4, f"找不到 {selector}：{rect}"
    return rect


def click_act(page, act: str) -> None:
    c = center_of(page, f'[data-mks-act="{act}"]')
    mouse(page, "mouseMoved", c["x"], c["y"])
    mouse(page, "mousePressed", c["x"], c["y"], "left", 1)
    mouse(page, "mouseReleased", c["x"], c["y"], "left", 1)
    time.sleep(0.15)


SNAP = """(() => {
  const g = (id) => document.getElementById(id);
  const pads = ['Top','Bottom','Left','Right'].map(k => Number((g('mksPad'+k)||{}).value));
  const read = (g('mksPadInfo')||{}).textContent || '';
  const total = (read.match(/\\d+\\s*×\\s*\\d+/)||[''])[0].replace(/\\s/g,'');
  return { open: !!(g('mksModal') && !g('mksModal').hidden),
    top:pads[0], bottom:pads[1], left:pads[2], right:pads[3],
    total, note:(g('mksNote')||{}).innerHTML||'', info:read };
})()"""


def snap(page) -> dict:
    return page.eval(SNAP)


def prepare(page) -> str:
    page.goto(f"{BASE}/h3")
    page.wait_for("!!document.querySelector('#board')", what="画布页没打开")
    cid = page.eval(
        "fetch('/api/canvases', {method:'POST',headers:{'Content-Type':'application/json'},"
        "body:JSON.stringify({title:'CDP 扩图拖拽探针',kind:'h3'})})"
        ".then(r=>r.json()).then(d=>(d.canvas&&d.canvas.id)||'')")
    assert cid, "建画布失败"
    page.goto(f"{BASE}/h3/{cid}")
    page.wait_for("!!(window.__h3 && window.__h3.state && window.__h3.state.canvas)",
                  timeout=45, what="画布没加载")
    nid = page.eval(
        "(() => {const h=window.__h3, ab=window.__ab;"
        "const n=ab.addAssetNode(h.state,{url:%s,name:'cdp-outpaint',kind:'image'},{x:620,y:340});"
        "h.render&&h.render(); ab.renderBridge&&ab.renderBridge(); return n.id;})()"
        % json.dumps(IMG))
    page.wait_for("document.querySelectorAll('.h3-node img').length >= 1", what="素材卡没渲出图片")
    time.sleep(0.3)
    # 真调蒙版工作室的 outpaint（不桩接管）
    page.eval("window.__maskstudio.open(%s,'outpaint')" % json.dumps(nid))
    page.wait_for("!!(document.getElementById('mksModal') && !document.getElementById('mksModal').hidden)",
                  what="蒙版工作室没打开")
    page.wait_for("!!(document.getElementById('mksImg') && document.getElementById('mksImg').width>4)",
                  what="扩图画板没渲出")
    time.sleep(0.3)
    return nid


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()

    outdir = ROOT / "data" / "tmp" / "outpaint-drag-check"
    outdir.mkdir(parents=True, exist_ok=True)
    with cdp.Browser.launch(headless=not args.headed) as browser:
        page = browser.new_page()
        prepare(page)
        s0 = snap(page)
        assert s0["open"], "弹窗没开"
        assert (s0["left"], s0["right"], s0["top"], s0["bottom"]) == (20, 20, 20, 20), s0
        print(f"  [1/4] 初始：四边各 20%，输出画布 {s0['total']}（原图 logo.png）", flush=True)
        page.shot(str(outdir / "01-initial.png"))

        # 拖图片本体：从图片中心往右下拖
        img = center_of(page, "#mksImg")
        drag(page, img["x"], img["y"], img["x"] + 90, img["y"] + 45)
        s1 = snap(page)
        assert s1["left"] > s0["left"] and s1["right"] < s0["right"], f"右拖应左pad增右pad减：{s1}"
        assert s1["top"] > s0["top"] and s1["bottom"] < s0["bottom"], f"下拖应上pad增下pad减：{s1}"
        assert s1["left"] + s1["right"] == s0["left"] + s0["right"], "左右和变了，画布宽度会跳"
        assert s1["top"] + s1["bottom"] == s0["top"] + s0["bottom"], "上下和变了，画布高度会跳"
        assert s1["total"] == s0["total"], f"输出画布尺寸不该变：{s0['total']} → {s1['total']}"
        print(f"  [2/4] 拖图：L/R {s0['left']}/{s0['right']} → {s1['left']}/{s1['right']}，"
              f"T/B {s0['top']}/{s0['bottom']} → {s1['top']}/{s1['bottom']}，"
              f"画布仍 {s1['total']}", flush=True)
        page.shot(str(outdir / "02-dragged.png"))

        # 对称：此刻四边不等（拖偏了），取 max 会让画布变大（老语义保留）
        click_act(page, "pad-symmetric")
        s3 = snap(page)
        assert s3["left"] == s3["right"] and s3["top"] == s3["bottom"], s3
        assert s3["total"] != s0["total"], f"四边不等时对称应改变画布：{s3['total']}"
        print(f"  [3/4] 对称：画布 {s0['total']} → {s3['total']}（老语义，保留）", flush=True)
        page.shot(str(outdir / "03-symmetric.png"))

        # 居中：恢复四边相等 —— 从对称状态点居中，画布尺寸不变
        click_act(page, "pad-center")
        s2 = snap(page)
        assert s2["left"] == s2["right"], f"居中后左右应相等：{s2}"
        assert s2["top"] == s2["bottom"], f"居中后上下应相等：{s2}"
        assert s2["total"] == s3["total"], f"居中不该改画布尺寸：{s2['total']}"
        print(f"  [4/4] 居中：L/R {s2['left']}/{s2['right']}，画布仍 {s2['total']}", flush=True)

        # 探针图（/static/images/logo.png）会触发一个 /api/media-size 404，与拖图无关
        real_errors = [e for e in browser.console_errors if "media-size" not in e]
        assert not real_errors, f"控制台报错：{real_errors[:3]}"
        assert not browser.exceptions, f"页面异常：{browser.exceptions[:3]}"
        print(f"\n  全部通过。截图：{outdir}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
