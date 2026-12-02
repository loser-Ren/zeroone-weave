# -*- coding: utf-8 -*-
"""用 CDP 真开浏览器，验「视频节点的右键工具」与「视频滑动对比」（2026-11-22）。

用户口径两句话，各对应一组断言：
  · 「插帧的入口也太难找了，选中节点，鼠标右键也要支持工具」
      → 视频节点右键菜单里必须有「插帧 ×2 / ×3」，点了要真的调到 __mt.interpolate；
  · 「对比是选中了两个节点或素材才出现，然后自动生成，视频还可以同步播放」
      → 选中两段视频后浮层**自动打开**并两路同步开播（不用点播放）；只选中一段时
        右键菜单里没有「滑动对比」；关掉后右键那条能把它叫回来（不带二级）。

只验前端交互，不跑生成链路：插帧在这里被桩掉（记录调用参数），真提交仍走 dock 那条
已验证的通道。

用法：
    ./.venv/Scripts/python.exe scripts/cdp_video_tools_check.py
    ./.venv/Scripts/python.exe scripts/cdp_video_tools_check.py --headed
退出码 0 = 全部断言通过。
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for path in (ROOT, ROOT / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import cdp  # noqa: E402

VID = "/assets/input/h3-lipsync_1795272680_7ed5e8123f_1795274398_964ec5.mp4"
VID_A = VID                      # 两段用查询串区分：src 能分辨，交换/同步才验得出来
VID_B = VID + "?v=b"
IMG_C = "/static/images/logo.png"   # 图片卡：不该出现在视频对比候选里
BASE = ""

MENU_SNAP = """(() => {
  const txt = (b) => ((b.querySelector('span') || b).textContent || '').trim();
  const m = document.querySelector('.h3-ctx:not([hidden])');
  const sub = document.querySelector('.nd-img-sub:not([hidden])');
  const items = m ? [...m.querySelectorAll(':scope > .h3-ctx-item')] : [];
  const cmp = items.find(b => txt(b) === '滑动对比');
  return {
    menuOpen: !!m,
    main: items.map(txt),
    cmpHasSub: !!(cmp && cmp.hasAttribute('data-nd-sub')),
    subOpen: !!sub,
    sub: sub ? [...sub.querySelectorAll('.h3-ctx-item')].map(txt) : [],
    calls: window.__mtCalls || []
  };
})()"""

CMP_SNAP = """(() => {
  const mask = document.querySelector('.cmp-mask');
  const va = document.querySelector('.cmp-vida');
  const vb = document.querySelector('.cmp-vidb');
  const ia = document.querySelector('.cmp-imga');
  const g = (s) => { const e = document.querySelector(s); return e ? e.textContent : ''; };
  return {
    open: !!(mask && !mask.hidden),
    isVideo: !!(mask && mask.classList.contains('is-video')),
    vHidden: [va ? va.style.display : 'x', vb ? vb.style.display : 'x'],
    vSrc: [va ? va.getAttribute('src') : '', vb ? vb.getAttribute('src') : ''],
    iHidden: [ia ? ia.style.display : 'x'],
    clipB: vb ? (vb.style.clipPath || '') : '',
    clipImg: document.querySelector('.cmp-imgb') ? (document.querySelector('.cmp-imgb').style.clipPath || '') : '',
    play: g('.cmp-play'),
    time: g('.cmp-time'),
    hint: g('.cmp-hint'),
    tagA: g('.cmp-taga'),
    tagB: g('.cmp-tagb'),
    state: window.__cmp2 && window.__cmp2.videoState ? window.__cmp2.videoState() : null
  };
})()"""


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((cdp.LOOPBACK, 0))
        return int(sock.getsockname()[1])


def mouse(page, kind: str, x: float, y: float, button: str = "none", count: int = 0,
          mods: int = 0) -> None:
    page.send("Input.dispatchMouseEvent", type=kind, x=x, y=y, button=button,
              clickCount=count, modifiers=mods)


def click(page, x: float, y: float, mods: int = 0) -> None:
    mouse(page, "mouseMoved", x, y, mods=mods)
    mouse(page, "mousePressed", x, y, "left", 1, mods=mods)
    mouse(page, "mouseReleased", x, y, "left", 1, mods=mods)


def right_click(page, x: float, y: float) -> None:
    """真右键：Chromium 在 mousePressed(button=right) 之后补发 contextmenu。"""
    mouse(page, "mouseMoved", x, y)
    mouse(page, "mousePressed", x, y, "right", 1)
    mouse(page, "mouseReleased", x, y, "right", 1)
    time.sleep(0.25)


def hover(page, x: float, y: float) -> None:
    """悬停意图：二级面板 120ms 后才开，得先稳稳停一下，再动 1px 触发 mouseover。"""
    mouse(page, "mouseMoved", x, y)
    time.sleep(0.2)
    mouse(page, "mouseMoved", x + 1, y)
    time.sleep(0.25)


def key(page, k: str, shift: bool = False) -> None:
    page.eval("document.dispatchEvent(new KeyboardEvent('keydown',{key:%s,shiftKey:%s,bubbles:true}))"
              % (json.dumps(k), "true" if shift else "false"))
    time.sleep(0.14)


def center_of(page, selector: str):
    rect = page.eval(
        "(() => {const el=document.querySelector(" + json.dumps(selector) + ");"
        "if(!el) return null; const r=el.getBoundingClientRect();"
        "return {x: r.left + r.width/2, y: r.top + r.height/2, w: r.width, h: r.height,"
        "l:r.left,t:r.top,r:r.right,b:r.bottom};})()")
    assert rect and rect["w"] > 4 and rect["h"] > 4, f"找不到 {selector}：{rect}"
    return rect


def item_center(page, label: str, scope: str = ".h3-ctx:not([hidden]) > .h3-ctx-item"):
    rect = page.eval(
        "(() => {const a=[...document.querySelectorAll(" + json.dumps(scope) + ")];"
        "const b=a.find(x=>((x.querySelector('span')||x).textContent||'').trim()==="
        + json.dumps(label) + ");"
        "if(!b) return null; const r=b.getBoundingClientRect();"
        "return {x: r.left + r.width/2, y: r.top + r.height/2};})()")
    assert rect, f"菜单里找不到「{label}」（scope={scope}）"
    return rect


def drag(page, x0: float, y0: float, x1: float, steps: int = 8) -> None:
    mouse(page, "mouseMoved", x0, y0)
    page.send("Input.dispatchMouseEvent", type="mousePressed", x=x0, y=y0, button="left",
              clickCount=1, buttons=1, pointerType="mouse")
    for i in range(1, steps + 1):
        mouse(page, "mouseMoved", x0 + (x1 - x0) * i / steps, y0)
    page.send("Input.dispatchMouseEvent", type="mouseReleased", x=x1, y=y0, button="left",
              clickCount=1, pointerType="mouse")
    time.sleep(0.25)


def prepare(page) -> dict:
    page.goto(f"{BASE}/h3")
    page.wait_for("!!document.querySelector('#board')", what="画布页没打开")
    cid = page.eval(
        "fetch('/api/canvases', {method:'POST',headers:{'Content-Type':'application/json'},"
        "body:JSON.stringify({title:'CDP 视频工具探针',kind:'h3'})})"
        ".then(r=>r.json()).then(d=>(d.canvas&&d.canvas.id)||'')")
    assert cid, "建画布失败"
    page.goto(f"{BASE}/h3/{cid}")
    page.wait_for("!!(window.__h3 && window.__h3.state && window.__h3.state.canvas)",
                  timeout=45, what="画布没加载")
    ids = page.eval(
        "(() => {const h=window.__h3, ab=window.__ab, s=h.state;"
        "const a=ab.addAssetNode(s,{url:%s,name:'vid-A',kind:'video'},{x:420,y:320});"
        "const b=ab.addAssetNode(s,{url:%s,name:'vid-B',kind:'video'},{x:860,y:320});"
        "ab.addAssetNode(s,{url:%s,name:'pic-C',kind:'image'},{x:860,y:760});"
        "h.render&&h.render(); return [a.id,b.id];})()"
        % (json.dumps(VID_A), json.dumps(VID_B), json.dumps(IMG_C)))
    assert isinstance(ids, list) and len(ids) == 2, f"建素材节点失败: {ids}"
    page.wait_for("document.querySelectorAll('.h3-node video').length >= 2",
                  what="两个视频素材卡没渲出播放器")
    # 插帧桩：真提交要 ComfyUI，这里只验「右键点下去会不会调到它、参数对不对」
    page.eval("window.__mtCalls = [];"
              "if (window.__mt) window.__mt.interpolate = function (id, m) {"
              "  window.__mtCalls.push([id, m]); };")
    time.sleep(0.35)
    return {"cid": cid, "ids": ids}


def cleanup(cid: str) -> None:
    import urllib.request
    ok = True
    for path in (f"/api/canvases/{cid}", f"/api/canvases/{cid}/purge"):
        try:
            req = urllib.request.Request(BASE + path, method="DELETE")
            urllib.request.urlopen(req, timeout=10).read()
        except Exception as exc:  # noqa: BLE001
            ok = False
            print(f"  [warn] 清理画布 {path} 失败：{exc}", flush=True)
    if ok:
        print("  [clean] 探针画布已删除（soft_delete + purge）", flush=True)


def start_server(port: int):
    import threading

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


def main() -> int:
    global BASE
    ap = argparse.ArgumentParser()
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()

    port = free_port()
    server = start_server(port)
    BASE = f"http://{cdp.LOOPBACK}:{port}"

    outdir = ROOT / "data" / "tmp" / "video-tools-check"
    outdir.mkdir(parents=True, exist_ok=True)
    try:
        return run(args, outdir)
    finally:
        try:
            server.should_exit = True
        except Exception:  # noqa: BLE001
            pass


def run(args, outdir: Path) -> int:
    with cdp.Browser.launch(headless=not args.headed) as browser:
        page = browser.new_page()
        info = prepare(page)
        ids = info["ids"]
        r1 = center_of(page, "#n_" + ids[0])

        def card_spot(r):
            # 卡片左上角内侧：避开缩略图上的按钮/角标（命中 UI 控件会被上游早退）
            return r["l"] + 26, r["t"] + 26

        # ① 视频节点右键 → 工具组里有插帧两项
        x, y = card_spot(r1)
        right_click(page, x, y)
        page.wait_for("!!document.querySelector('.h3-ctx:not([hidden])')", what="右键菜单没弹出来")
        m = page.eval(MENU_SNAP)
        assert "插帧 ×2（帧率翻倍）" in m["main"], f"右键菜单里没有插帧 ×2：{m['main']}"
        assert "插帧 ×3" in m["main"], f"右键菜单里没有插帧 ×3：{m['main']}"
        assert "截帧工作室…" in m["main"], f"截帧入口不该被挤掉：{m['main']}"
        print(f"  [1/10] 视频右键 → {m['main']}", flush=True)
        page.shot(str(outdir / "01-video-menu.png"))

        # ② 点插帧 ×2 → 调到 __mt.interpolate(id, 2)
        c = item_center(page, "插帧 ×2（帧率翻倍）")
        click(page, c["x"], c["y"])
        time.sleep(0.25)
        m = page.eval(MENU_SNAP)
        assert m["calls"] == [[ids[0], 2]], f"插帧 ×2 没调到 __mt.interpolate：{m['calls']}"
        assert not m["menuOpen"], "点完插帧菜单该收起来"
        print("  [2/10] 插帧 ×2 → __mt.interpolate(id, 2)", flush=True)

        # ③ 再来一次 ×3
        right_click(page, x, y)
        page.wait_for("!!document.querySelector('.h3-ctx:not([hidden])')", what="右键菜单没弹出来")
        c = item_center(page, "插帧 ×3")
        click(page, c["x"], c["y"])
        time.sleep(0.25)
        m = page.eval(MENU_SNAP)
        assert m["calls"] == [[ids[0], 2], [ids[0], 3]], f"插帧 ×3 没调到：{m['calls']}"
        print("  [3/10] 插帧 ×3 → __mt.interpolate(id, 3)", flush=True)

        # ④ 只选中一段：右键菜单里不该有「滑动对比」（要两个才能比）
        page.eval("window.__msel && window.__msel.clear && window.__msel.clear()")
        time.sleep(0.15)
        right_click(page, x, y)
        page.wait_for("!!document.querySelector('.h3-ctx:not([hidden])')", what="右键菜单没弹出来")
        m = page.eval(MENU_SNAP)
        assert "滑动对比" not in m["main"], f"只选中一段时不该出现「滑动对比」：{m['main']}"
        print("  [4/10] 单段右键 → 没有「滑动对比」（插帧仍在）", flush=True)
        key(page, "Escape")
        time.sleep(0.2)

        # ⑤ 选中两段 → 对比浮层自动打开，且是视频版（两路 <video> 有 src）
        # 选中交互本身由 cdp_img_compare_check 覆盖（Ctrl 单击 / 框选），这里直接改
        # 选中集：视频卡标题栏在左上角，按 offset 点容易落到标题上，验的东西会跑偏。
        page.eval("window.__msel.set(%s)" % json.dumps(ids))
        page.wait_for("!!document.querySelector('.cmp-mask:not([hidden])')", what="选中两段后浮层没自动打开")
        page.wait_for("(() => {const a=document.querySelector('.cmp-vida');"
                      "return a && !!a.getAttribute('src');})()", what="左路视频没载入")
        s0 = page.eval(CMP_SNAP)
        assert s0["isVideo"], "浮层没切到视频模式（.cmp-mask 缺 is-video）"
        assert s0["vHidden"] == ["", ""], f"两路 video 应可见：{s0['vHidden']}"
        assert s0["iHidden"][0] == "none", "视频模式下图片层该隐藏"
        assert s0["clipImg"] == "", "视频模式不该用图片层承 clip"
        print(f"  [5/10] 选中两段 → 浮层自动打开：{s0['tagA']} ⇄ {s0['tagB']}", flush=True)
        page.shot(str(outdir / "05-auto-open.png"))

        # ⑥ 自动同步播放（不点播放按钮）：两路都动、误差 < 0.25s
        page.wait_for("(() => {const s=window.__cmp2.videoState();"
                      "return s && s.playing;})()", what="视频对比打开后没有自动播放")
        time.sleep(0.9)
        s1 = page.eval(CMP_SNAP)
        st = s1["state"]
        assert st and st["playing"], f"自动播放没跑起来：{st}"
        assert st["a"]["t"] > 0.2 and st["b"]["t"] > 0.2, f"两路都该往前走：{st}"
        drift = abs(st["a"]["t"] - st["b"]["t"])
        assert drift < 0.25, f"两路不同步（差 {drift:.3f}s）：{st}"
        print(f"  [6/10] 自动同步播放：a={st['a']['t']:.2f}s b={st['b']['t']:.2f}s（差 {drift:.2f}s）", flush=True)
        page.shot(str(outdir / "06-video-open.png"))

        # ⑦ 拖分割线到 30%：clip 加在 vidB 上
        stage = center_of(page, ".cmp-stage")
        drag(page, stage["l"] + stage["w"] * 0.5, stage["t"] + stage["h"] * 0.5,
             stage["l"] + stage["w"] * 0.3)
        s2 = page.eval(CMP_SNAP)
        assert s2["clipB"], f"拖动后视频层没有 clip-path：{s2}"
        assert "70" in s2["clipB"] or "69" in s2["clipB"] or "68" in s2["clipB"], \
            f"分割线应到 30% 附近：{s2['clipB']}"
        print(f"  [7/10] 拖到 30% → vidB.clipPath={s2['clipB']}", flush=True)

        # ⑧ 逐帧 + Esc：暂停并关闭
        before = page.eval("window.__cmp2.videoState().a.t")
        key(page, ".")
        after = page.eval("window.__cmp2.videoState().a.t")
        assert after != before, f"按 . 该往前走一帧：{before} → {after}"
        key(page, "Escape")
        page.wait_for("(() => {const m=document.querySelector('.cmp-mask');"
                      "return !m || m.hidden;})()", what="Esc 没关掉浮层")
        paused = page.eval("(() => {const a=document.querySelector('.cmp-vida');"
                           "return a ? a.paused : true;})()")
        assert paused, "关掉浮层后视频必须暂停（否则后台一直在解码）"
        print("  [8/10] 逐帧退进 + Esc 关闭（视频已暂停）", flush=True)
        page.shot(str(outdir / "08-video-closed.png"))

        # ⑨ 还选着这两段 → 右键「滑动对比」直接开（无二级）
        time.sleep(0.4)
        assert page.eval("!document.querySelector('.cmp-mask') || document.querySelector('.cmp-mask').hidden"), \
            "Esc 关掉后浮层又自己弹回来了"
        right_click(page, x, y)
        page.wait_for("!!document.querySelector('.h3-ctx:not([hidden])')", what="右键菜单没弹出来")
        m = page.eval(MENU_SNAP)
        assert "滑动对比" in m["main"], f"菜单里没有「滑动对比」：{m['main']}"
        assert not m["cmpHasSub"], "选中两段时，「滑动对比」应直接开，不该挂二级"
        c = item_center(page, "滑动对比")
        click(page, c["x"], c["y"])
        page.wait_for("!!document.querySelector('.cmp-mask:not([hidden])')", what="右键入口的浮层没打开")
        assert page.eval(CMP_SNAP)["isVideo"], "右键打开的不是视频版浮层"
        print("  [9/10] 关掉后右键「滑动对比」→ 直接开视频浮层（无二级）", flush=True)
        page.shot(str(outdir / "09-ctx-open.png"))

        # ⑩ 再 Esc：收掉，且不会再自动弹（同一对只自动开一次）
        key(page, "Escape")
        time.sleep(0.4)
        assert page.eval("!document.querySelector('.cmp-mask') || document.querySelector('.cmp-mask').hidden"), \
            "Esc 之后浮层又自己弹回来了"
        print("  [10/10] Esc 收掉后不再自动弹回", flush=True)

        cleanup(info["cid"])

    print("cdp_video_tools_check: 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
