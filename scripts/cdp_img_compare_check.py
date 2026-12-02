# -*- coding: utf-8 -*-
"""用 CDP 真开浏览器，验「选中两张图片 → 滑动对比」交互（2026-11-21）。

只验前端交互，不跑生成链路：
  · 建画布 → 注入两张图片素材节点（同一张 logo，B 带查询串以便区分 src）；
  · ① Ctrl+单击两个节点（加选）→ 选中两个同类媒体，对比浮层**自动生成**；
  · ② Esc 关掉 → 浮层收、选中保留、胶囊出现，且同一对不会自己弹回；
  · ③ 点胶囊 → 浮层重新打开（关掉之后再叫回来的入口）；
  · ④ 用 Pointer Events 真拖分割线到 30% → clip-path inset 跟着变；
  · ⑤ 键盘 ←/→（±1%，Shift ±10%）、A / B 整幅对照；
  · ⑥ 「交换左右」按钮 + S 键 → 两层 img 的 src 对调；
  · ⑦ Esc 只关浮层（选中集保留、胶囊还在）；再按一次 Esc 才回落到 msel 的清空选中。
  · ⑧ 只选中一张 → 右键菜单里**没有**「滑动对比」（用户：「对比是选中了两个节点
       或素材才出现」）；
  · ⑨ 选中两张后右键 → 这一条出现且不带二级，点了开出同一对图。

用法：
    ./.venv/Scripts/python.exe scripts/cdp_img_compare_check.py
    ./.venv/Scripts/python.exe scripts/cdp_img_compare_check.py --headed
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

IMG_A = "/static/images/logo.png"
IMG_B = "/static/images/logo.png?v=cmp-b"   # 同一张图加查询串：src 必须能区分，交换才验得出来
VIDEO_C = "/assets/input/cmp-video.mp4"     # 不存在也没关系：只要它是 .mp4，就不该进图片对比候选
BASE = "http://127.0.0.1:3200"
MOD_CTRL = 2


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
    time.sleep(0.15)


def drag_with_ctrl(page, x0: float, y0: float, x1: float, y1: float) -> None:
    """Ctrl+左键框选（canvas-multi-select 的 marquee 入口）。"""
    mouse(page, "mouseMoved", x0, y0, mods=MOD_CTRL)
    mouse(page, "mousePressed", x0, y0, "left", 1, mods=MOD_CTRL)
    steps = 8
    for i in range(1, steps + 1):
        f = i / steps
        mouse(page, "mouseMoved", x0 + (x1 - x0) * f, y0 + (y1 - y0) * f, mods=MOD_CTRL)
        time.sleep(0.02)
    mouse(page, "mouseReleased", x1, y1, "left", 1, mods=MOD_CTRL)
    time.sleep(0.25)


def drag_plain(page, x0: float, y0: float, x1: float, y1: float) -> None:
    mouse(page, "mouseMoved", x0, y0)
    mouse(page, "mousePressed", x0, y0, "left", 1)
    steps = 8
    for i in range(1, steps + 1):
        f = i / steps
        mouse(page, "mouseMoved", x0 + (x1 - x0) * f, y0 + (y1 - y0) * f)
        time.sleep(0.02)
    mouse(page, "mouseReleased", x1, y1, "left", 1)
    time.sleep(0.15)


def right_click(page, x: float, y: float) -> None:
    """真右键：Chromium 在 mousePressed(button=right) 之后补发 contextmenu。"""
    mouse(page, "mouseMoved", x, y)
    mouse(page, "mousePressed", x, y, "right", 1)
    mouse(page, "mouseReleased", x, y, "right", 1)
    time.sleep(0.2)


def key(page, k: str, shift: bool = False) -> None:
    page.eval("document.dispatchEvent(new KeyboardEvent('keydown',{key:%s,shiftKey:%s,bubbles:true}))"
              % (json.dumps(k), "true" if shift else "false"))
    time.sleep(0.12)


def center_of(page, selector: str):
    rect = page.eval(
        "(() => {const el=document.querySelector(" + json.dumps(selector) + ");"
        "if(!el) return null; const r=el.getBoundingClientRect();"
        "return {x: r.left + r.width/2, y: r.top + r.height/2, w: r.width, h: r.height,"
        "l:r.left,t:r.top,r:r.right,b:r.bottom};})()")
    assert rect and rect["w"] > 4 and rect["h"] > 4, f"找不到 {selector}：{rect}"
    return rect


SNAP = """(() => {
  const g = (s) => document.querySelector(s);
  const mask = g('.cmp-mask');
  const bar = g('.cmp-bar');
  const imgA = g('.cmp-imga'), imgB = g('.cmp-imgb'), line = g('.cmp-line');
  return {
    barVisible: !!(bar && !bar.hidden),
    maskOpen: !!(mask && !mask.hidden),
    aLoaded: !!(imgA && imgA.complete && imgA.naturalWidth > 4),
    bLoaded: !!(imgB && imgB.complete && imgB.naturalWidth > 4),
    aSrc: imgA ? (imgA.dataset.src || '') : '',
    bSrc: imgB ? (imgB.dataset.src || '') : '',
    linePct: line ? parseFloat(line.style.left) : NaN,
    clipB: imgB ? (imgB.style.clipPath || '') : '',
    title: mask ? (mask.querySelector('.cmp-title') || {}).textContent || '' : '',
    selSize: (window.__msel && window.__msel.selection) ? window.__msel.selection().length : -1
  };
})()"""


def snap(page) -> dict:
    return page.eval(SNAP)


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
    sub: sub ? [...sub.querySelectorAll('.h3-ctx-item')].map(txt) : []
  };
})()"""


def menu_snap(page) -> dict:
    return page.eval(MENU_SNAP)


def item_center(page, label: str, scope: str = ".h3-ctx:not([hidden]) > .h3-ctx-item"):
    rect = page.eval(
        "(() => {const a=[...document.querySelectorAll(" + json.dumps(scope) + ")];"
        "const b=a.find(x=>((x.querySelector('span')||x).textContent||'').trim()==="
        + json.dumps(label) + ");"
        "if(!b) return null; const r=b.getBoundingClientRect();"
        "return {x: r.left + r.width/2, y: r.top + r.height/2};})()")
    assert rect, f"菜单里找不到「{label}」（scope={scope}）"
    return rect


def hover(page, x: float, y: float) -> None:
    """悬停意图：二级面板 120ms 后才开，得先稳稳停一下，再动 1px 触发 mouseover。"""
    mouse(page, "mouseMoved", x, y)
    time.sleep(0.18)
    mouse(page, "mouseMoved", x + 1, y)
    time.sleep(0.18)


def prepare(page) -> dict:
    page.goto(f"{BASE}/h3")
    page.wait_for("!!document.querySelector('#board')", what="画布页没打开")
    cid = page.eval(
        "fetch('/api/canvases', {method:'POST',headers:{'Content-Type':'application/json'},"
        "body:JSON.stringify({title:'CDP 图片滑动对比探针',kind:'h3'})})"
        ".then(r=>r.json()).then(d=>(d.canvas&&d.canvas.id)||'')")
    assert cid, "建画布失败"
    page.goto(f"{BASE}/h3/{cid}")
    page.wait_for("!!(window.__h3 && window.__h3.state && window.__h3.state.canvas)",
                  timeout=45, what="画布没加载")
    ids = page.eval(
        "(() => {const h=window.__h3, ab=window.__ab, s=h.state;"
        "const a=ab.addAssetNode(s,{url:%s,name:'cmp-A',kind:'image'},{x:420,y:300});"
        "const b=ab.addAssetNode(s,{url:%s,name:'cmp-B',kind:'image'},{x:840,y:300});"
        # 再放一个视频素材卡：候选列表只该列图片，视频不能出现在二级里
        "ab.addAssetNode(s,{url:%s,name:'cmp-V',kind:'video'},{x:1180,y:920});"
        "h.render&&h.render(); return [a.id,b.id];})()"
        % (json.dumps(IMG_A), json.dumps(IMG_B), json.dumps(VIDEO_C)))
    assert isinstance(ids, list) and len(ids) == 2, f"建素材节点失败: {ids}"
    page.wait_for("document.querySelectorAll('.h3-node img').length >= 2",
                  what="两张素材卡没渲出")
    time.sleep(0.4)
    return {"cid": cid, "ids": ids}


def cleanup(cid: str) -> None:
    """探针画布收尾：soft_delete + purge。删失败只提示，不算门禁失败。"""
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
    """进程内起一份后端（与 cdp_img_menu_check 同款）：探针自己保证有服务，
    不用先手动开 run.py —— 之前踩过「以为 3200 上跑的是新代码，其实是旧实例」。"""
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

    outdir = ROOT / "data" / "tmp" / "img-compare-check"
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
        r2 = center_of(page, "#n_" + ids[1])

        # ① Ctrl+单击两张卡（加选）：选中两个同类媒体，对比直接生成（不再需要点胶囊）
        def card_spot(r):
            # 卡片左上角内侧：避开缩略图上的按钮/角标（命中 UI 控件会被 uiTarget 早退）
            return r["l"] + 26, r["t"] + 26

        x, y = card_spot(r1)
        click(page, x, y, MOD_CTRL)
        x, y = card_spot(r2)
        click(page, x, y, MOD_CTRL)
        page.wait_for("window.__msel && window.__msel.selection().length === 2",
                      what="Ctrl+单击两个节点后选中集不是 2")
        page.wait_for("!!(document.querySelector('.cmp-mask') && !document.querySelector('.cmp-mask').hidden)",
                      what="选中两张后对比浮层没有自动打开")
        page.wait_for("!!(document.querySelector('.cmp-imga') && document.querySelector('.cmp-imga').complete "
                      "&& document.querySelector('.cmp-imga').naturalWidth>4)", what="左图没载入")
        page.wait_for("!!(document.querySelector('.cmp-imgb') && document.querySelector('.cmp-imgb').complete "
                      "&& document.querySelector('.cmp-imgb').naturalWidth>4)", what="右图没载入")
        s = snap(page)
        assert abs(s["linePct"] - 50) < 2, f"初始分割线应为 50%，实际 {s['linePct']}"
        assert s["aSrc"] == IMG_A and s["bSrc"] == IMG_B, f"左右初始顺序不对：{s['aSrc']} / {s['bSrc']}"
        assert not s["barVisible"], "浮层已经自动开了，胶囊不该还占一层"
        print("  [1/9] Ctrl+单击 2 张图片卡 → 选中 2 个，对比浮层自动生成（分割线 50%）", flush=True)
        page.shot(str(outdir / "01-auto-open.png"))

        # ② Esc 关掉：选中集保留、胶囊出现；同一对不会再自己弹回来
        key(page, "Escape")
        s = snap(page)
        assert not s["maskOpen"], "Esc 后浮层没关"
        assert s["selSize"] == 2, f"Esc 关浮层不该动选中集，实际 {s['selSize']}"
        assert s["barVisible"], "关掉后胶囊应该出现（点它叫回来）"
        time.sleep(0.5)
        assert not snap(page)["maskOpen"], "Esc 关掉后浮层又自己弹回来了"
        print("  [2/9] Esc → 浮层收、选中保留、胶囊出现，且不会自己弹回", flush=True)
        page.shot(str(outdir / "02-bar.png"))

        # ③ 点胶囊 → 重新打开（同一对，不用重选）
        bar = center_of(page, ".cmp-bar [data-c='compare']")
        click(page, bar["x"], bar["y"])
        page.wait_for("!!(document.querySelector('.cmp-mask') && !document.querySelector('.cmp-mask').hidden)",
                      what="点胶囊后浮层没打开")
        s = snap(page)
        assert s["aSrc"] == IMG_A and s["bSrc"] == IMG_B, f"胶囊开的不是同一对：{s['aSrc']} / {s['bSrc']}"
        print("  [3/9] 点胶囊 → 浮层回来（关掉之后再叫回来的入口）", flush=True)
        page.shot(str(outdir / "03-open-50.png"))

        # ④ 真拖分割线到 ~30%：clip-path inset 跟着变（右边露出更多下层图）
        stage = center_of(page, ".cmp-stage")
        handle = center_of(page, ".cmp-handle")
        target_pct = 30
        sx = stage["l"] + stage["w"] * target_pct / 100.0
        drag_plain(page, handle["x"], handle["y"], sx, handle["y"])
        s = snap(page)
        assert abs(s["linePct"] - target_pct) < 4, f"拖后分割线应≈{target_pct}%，实际 {s['linePct']}"
        assert "inset(" in s["clipB"] and str(100 - target_pct) in s["clipB"], \
            f"clip-path 没跟上：{s['clipB']}"
        print(f"  [4/9] 拖分割线 → {s['linePct']:.0f}%，clipPath={s['clipB']}", flush=True)
        page.shot(str(outdir / "04-drag-30.png"))

        # ⑤ 键盘：← 微调 1%、Shift+← 10%、A / B 整幅对照
        base_pct = s["linePct"]
        key(page, "ArrowLeft")
        s = snap(page)
        assert abs(s["linePct"] - max(0, base_pct - 1)) < 1.5, f"← 应减 1%，实际 {s['linePct']}"
        key(page, "ArrowLeft", shift=True)
        s2 = snap(page)
        assert s2["linePct"] <= s["linePct"] - 9, f"Shift+← 应减 10%，实际 {s2['linePct']}"
        key(page, "a")
        sa = snap(page)
        assert sa["linePct"] == 0 and "100%" in sa["clipB"], f"A 应整幅看 A：{sa['linePct']} / {sa['clipB']}"
        key(page, "b")
        sb = snap(page)
        assert sb["linePct"] == 100 and "0%" in sb["clipB"] and "100%" not in sb["clipB"], \
            f"B 应整幅看 B：{sb['linePct']} / {sb['clipB']}"
        print(f"  [5/9] 键盘 ←/Shift+← 微调，A→{sa['linePct']:.0f}% / B→{sb['linePct']:.0f}%（整幅对照）", flush=True)
        page.shot(str(outdir / "05-key-b.png"))

        # ⑥ 交换左右：按钮一次、S 键一次，两次之后应回到原位
        swap = center_of(page, ".cmp-swap")
        click(page, swap["x"], swap["y"])
        s = snap(page)
        assert s["aSrc"] == IMG_B and s["bSrc"] == IMG_A, \
            f"交换后 src 没对调：a={s['aSrc']} b={s['bSrc']}"
        taga = page.eval("document.querySelector('.cmp-taga').textContent")
        tagb = page.eval("document.querySelector('.cmp-tagb').textContent")
        # 标签现在带分辨率（「cmp-B · 256×256」），只比前缀
        assert taga.startswith("cmp-B") and tagb.startswith("cmp-A"), \
            f"交换后左右标签没互换: {taga} / {tagb}"
        print(f"  [6/9] 交换左右 → 左「{taga}」右「{tagb}」", flush=True)
        page.shot(str(outdir / "06-swapped.png"))
        key(page, "s")
        s = snap(page)
        assert s["aSrc"] == IMG_A and s["bSrc"] == IMG_B, f"S 键没换回来：{s['aSrc']} / {s['bSrc']}"

        # ⑦ Esc 只关浮层：选中集保留、胶囊还在；再按一次才清空选中（msel 语义）
        key(page, "Escape")
        s = snap(page)
        assert not s["maskOpen"], "Esc 后浮层没关"
        assert s["selSize"] == 2, f"Esc 关浮层不该动选中集，实际 {s['selSize']}"
        assert s["barVisible"], "Esc 关浮层后胶囊应还在（选中没丢）"
        key(page, "Escape")
        s = snap(page)
        assert s["selSize"] == 0, f"第二次 Esc 应回落到 msel 清空选中，实际 {s['selSize']}"
        assert not s["barVisible"], "选中清空后胶囊应隐藏"
        print("  [7/9] Esc → 只关浮层（选中保留、胶囊还在）；再 Esc → 清空选中、胶囊隐藏", flush=True)

        # ⑧ 只选中一张：右键菜单里不该有「滑动对比」（有可比的两个才谈得上对比）
        page.eval("window.__msel.clear()")
        time.sleep(0.15)
        x, y = card_spot(r1)
        right_click(page, x, y)
        page.wait_for("!!document.querySelector('.h3-ctx:not([hidden])')", what="右键菜单没弹出来")
        m = menu_snap(page)
        assert "滑动对比" not in m["main"], f"只选中一张时不该出现「滑动对比」：{m['main']}"
        assert m["main"] and m["main"][-1] == "删除节点", f"末项应是删除节点：{m['main']}"
        print(f"  [8/9] 单张右键 → 没有「滑动对比」（{len(m['main'])} 项，末项删除节点）", flush=True)
        page.shot(str(outdir / "08-ctx-no-cmp.png"))

        # ⑨ 选中两张 → 自动开；关掉后右键，这一条回来并直接打开同一对
        key(page, "Escape")          # 收掉菜单
        time.sleep(0.15)
        page.eval("window.__msel.set(%s)" % json.dumps(ids))
        page.wait_for("!!(document.querySelector('.cmp-mask') && !document.querySelector('.cmp-mask').hidden)",
                      what="选中两张后浮层没有自动打开")
        key(page, "Escape")          # 先关掉，模拟「关了之后用菜单叫回来」
        time.sleep(0.2)
        right_click(page, x, y)
        page.wait_for("!!document.querySelector('.h3-ctx:not([hidden])')", what="右键菜单没弹出来（第二次）")
        m = menu_snap(page)
        assert "滑动对比" in m["main"], f"选中两张后右键应有「滑动对比」：{m['main']}"
        assert not m["cmpHasSub"], "这条不该带二级（对比对象就是选中的另一个）"
        c = item_center(page, "滑动对比")
        click(page, c["x"], c["y"])
        page.wait_for("!!(document.querySelector('.cmp-mask') && !document.querySelector('.cmp-mask').hidden)",
                      what="右键「滑动对比」没打开浮层")
        s = snap(page)
        assert s["aSrc"] == IMG_A and s["bSrc"] == IMG_B, \
            f"右键入口开错了一对：a={s['aSrc']} b={s['bSrc']}"
        print(f"  [9/9] 选中两张后右键「滑动对比」→ 直接开同一对（左 {s['aSrc']} 右 {s['bSrc']}）", flush=True)
        page.shot(str(outdir / "09-ctx-open.png"))
        key(page, "Escape")
        time.sleep(0.15)

        # 顺手把探针画布删掉，别在画布列表里留垃圾。
        # 直接走 HTTP，不在页面里 fetch：页面侧那条 DELETE 有时在 onbeforeunload 前被丢掉，
        # 上一轮就在画布列表里留了 5 个「CDP 图片滑动对比探针」。
        cleanup(info["cid"])

    print("cdp_img_compare_check: 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
