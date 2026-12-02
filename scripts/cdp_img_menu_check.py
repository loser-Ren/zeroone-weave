# -*- coding: utf-8 -*-
"""用 CDP 真开浏览器，验图片节点右键菜单的两级结构（图片基础操作 / AI 图像工具）。

只验菜单与路由这件事，所以不跑生成链路：
  · 主菜单只剩高频四项 + 图片基础操作 › + AI 图像工具 › + 删除节点；
    单张右键不出现「滑动对比」（选中两个同类媒体才会有，见 cdp_img_compare_check）；
  · 悬停「图片基础操作」展开二级（裁剪 / 左右旋转 / 水平垂直翻转 / 重置尺寸 / 放大图片）；
  · 悬停「AI 图像工具」复用同一块二级面板换成三项（局部重绘 / 元素移除 / 扩图画板），
    点下去要调到 __maskstudio.open(id, mode)；
  · 二级项真的会调到对应模块（__mt / __maskstudio 都用桩接管，
    不碰后端 ffmpeg / Pillow，也不弹蒙版工作室的真模态）；
  · **真实轨迹**：从父项连续多步 mouseMoved 斜穿主菜单到二级项——这段路径以前会把
    二级收掉 / 把内容换成另一个父项的（2026-11-21「二级菜单没办法选到」），
    所以必须走折线，不能直接跳到目标中心；
  · 菜单贴到视口右缘时，二级自动翻到左边，且不越界；
  · Esc 一次收起两级；
  · 最后一段把桩换回真 __mt，真跑一次「水平翻转」——前六段只证明菜单路由对，
    证明不了点了真出图（2026-11-21 的 out 作用域 bug 就是打桩漏过去的）。

用法：
    ./.venv/Scripts/python.exe scripts/cdp_img_menu_check.py
    ./.venv/Scripts/python.exe scripts/cdp_img_menu_check.py --headed
退出码 0 = 全部断言通过。
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for path in (ROOT, ROOT / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import cdp  # noqa: E402

IMG = "/static/images/logo.png"   # 探针贴图：仓库里的真 PNG，不写产物、不连 ComfyUI

# 2026-11-22：对比改成「选中两个同类媒体才出现」，这条探针场景是单张右键 → 不该有
MAIN_WANT = ["重命名 / 分类…", "保存到我的资产", "下载图片", "复制", "复制图片链接",
             "图片基础操作", "AI 图像工具", "删除节点"]
# 2026-11-22（用户：「图片放大放到这个工具中，替换之前的」）：两种放大合成「放大图片…」
# 挂在「图片基础操作」里，AI 组只剩会重画画面的三条。
SUB_WANT = ["裁剪图片…", "向左旋转 90°", "向右旋转 90°", "水平翻转", "垂直翻转",
            "重置尺寸", "放大图片…"]
MASK_WANT = ["局部重绘…", "元素移除…", "扩图画板…"]

# 主菜单项（排除共用 .h3-ctx 皮的那块二级面板，否则两层会被一起扫到）
MAIN_SCOPE = ".h3-ctx:not(.nd-img-sub):not([hidden]) > .h3-ctx-item"
SUB_SCOPE = ".nd-img-sub:not([hidden]) .h3-ctx-item"

SNAP = """(() => {
  const m = document.querySelector('.h3-ctx:not(.nd-img-sub):not([hidden])');
  const sub = document.querySelector('.nd-img-sub:not([hidden])');
  const box = (el) => { if (!el) return null; const r = el.getBoundingClientRect();
    return {l: Math.round(r.left), t: Math.round(r.top),
            r: Math.round(r.right), b: Math.round(r.bottom)}; };
  const parents = m ? [...m.querySelectorAll('.nd-ctx-parent')] : [];
  return {
    menuOpen: !!m,
    menuRect: box(m),
    main: m ? [...m.querySelectorAll(':scope > .h3-ctx-item')]
      .map(b => ((b.querySelector('span') || b).textContent || '').trim()) : [],
    parents: parents.map(b => ((b.querySelector('span') || b).textContent || '').trim()),
    parentChevron: parents.length > 0 && parents.every(b => !!b.querySelector('em')),
    subOpen: !!sub,
    subRect: box(sub),
    sub: sub ? [...sub.querySelectorAll('.h3-ctx-item')]
      .map(b => ((b.querySelector('span') || b).textContent || '').trim()) : [],
    calls: window.__calls || null,
    vw: innerWidth, vh: innerHeight
  };
})()"""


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


# ---------------------------------------------------------------- 输入

def mouse(page, kind: str, x: float, y: float, button: str = "none", count: int = 0) -> None:
    page.send("Input.dispatchMouseEvent", type=kind, x=x, y=y, button=button, clickCount=count)


def right_click(page, x: float, y: float) -> None:
    mouse(page, "mouseMoved", x, y)
    mouse(page, "mousePressed", x, y, "right", 1)
    mouse(page, "mouseReleased", x, y, "right", 1)


def hover(page, x: float, y: float) -> None:
    mouse(page, "mouseMoved", x, y)
    time.sleep(0.05)
    mouse(page, "mouseMoved", x + 1, y)


def left_click(page, x: float, y: float) -> None:
    mouse(page, "mouseMoved", x, y)
    mouse(page, "mousePressed", x, y, "left", 1)
    mouse(page, "mouseReleased", x, y, "left", 1)


def center_of(page, selector: str, index: int = 0):
    rect = page.eval(
        "(() => {const a=[...document.querySelectorAll(" + json.dumps(selector) + ")];"
        "const el=a[" + str(index) + "]; if(!el) return null;"
        "const r=el.getBoundingClientRect();"
        "return {x: r.left + r.width/2, y: r.top + r.height/2, w: r.width, h: r.height};})()")
    assert rect and rect["w"] > 4 and rect["h"] > 4, f"找不到可点的 {selector}[{index}]：{rect}"
    return rect


def item_center(page, label: str, scope: str = MAIN_SCOPE):
    rect = page.eval(
        "(() => {const a=[...document.querySelectorAll(" + json.dumps(scope) + ")];"
        "const b=a.find(x=>((x.querySelector('span')||x).textContent||'').trim()===" + json.dumps(label) + ");"
        "if(!b) return null; const r=b.getBoundingClientRect();"
        "return {x: r.left + r.width/2, y: r.top + r.height/2};})()")
    assert rect, f"菜单里找不到「{label}」"
    return rect


def wait_snap(page, pred, timeout: float = 10.0, what: str = "") -> dict:
    start = time.time()
    seen = None
    while time.time() - start < timeout:
        seen = page.eval(SNAP)
        if pred(seen):
            return seen
        time.sleep(0.1)
    raise AssertionError(f"等超时：{what}\n最后状态：{json.dumps(seen, ensure_ascii=False)[:500]}")


def shot(page, outdir: Path, name: str) -> None:
    path = page.shot(str(outdir / name))
    print(f"    📷 {path}", flush=True)


# ---------------------------------------------------------------- 场景

ADD_NODE = """(() => {
  const h = window.__h3, ab = window.__ab;
  const node = ab.addAssetNode(h.state, {url: %s, name: 'cdp-img', kind: 'image'}, {x: %d, y: %d});
  h.render && h.render();
  ab.renderBridge && ab.renderBridge();
  return node.id;
})()"""


def add_node(page, x: int, y: int) -> str:
    return page.eval(ADD_NODE % (json.dumps(IMG), int(x), int(y)))

STUB_MT = """(() => {
  window.__calls = null;
  window.__mtReal = window.__mt;      // [7] 要用真模块跑一次旋转，先存着
  window.__mt = {
    crop: (id) => { window.__calls = ['crop', id]; },
    runImageOp: (id, action) => { window.__calls = [action, id]; },
    frame: () => {}, quickFrame: () => {}
  };
  /* 蒙版工作室也用桩：真 open() 会建模态、拉模型列表，探针只验菜单路由 */
  window.__maskstudio = {
    version: 'stub',
    modes: ['inpaint', 'outpaint', 'remove'],
    open: (id, mode) => { window.__calls = ['studio', mode, id]; },
    upscale: (id) => { window.__calls = ['upscale', id]; },
    close: () => {}
  };
})()"""


def prepare(page, base: str) -> str:
    page.goto(f"{base}/h3")
    page.wait_for("!!document.querySelector('#board')", what="画布页没打开")
    cid = page.eval(
        "fetch('/api/canvases', {method:'POST',headers:{'Content-Type':'application/json'},"
        "body:JSON.stringify({title:'CDP 图片菜单探针',kind:'h3'})})"
        ".then(r=>r.json()).then(d=>(d.canvas&&d.canvas.id)||'')")
    assert cid, "建画布失败"
    page.goto(f"{base}/h3/{cid}")
    page.wait_for("!!(window.__h3 && window.__h3.state && window.__h3.state.canvas)",
                  timeout=45, what="画布没加载")
    page.eval(STUB_MT)
    add_node(page, 620, 340)
    page.wait_for("document.querySelectorAll('.h3-node img').length >= 1",
                  what="素材卡没渲出图片")
    time.sleep(0.3)
    return cid


def check_main_menu(page, outdir: Path) -> None:
    print("  [1/6] 主菜单层级（八项，两个工具箱各收二级；单张不给滑动对比）", flush=True)
    c = center_of(page, ".h3-node img")
    right_click(page, c["x"], c["y"])
    s = wait_snap(page, lambda x: x["menuOpen"], what="右键菜单没弹出来")
    assert s["main"] == MAIN_WANT, f"主菜单项不对：{s['main']}"
    assert not s["subOpen"], f"二级不该默认展开：{s}"
    assert s["parents"] == ["图片基础操作", "AI 图像工具"], f"父项不对：{s['parents']}"
    assert "滑动对比" not in s["main"], "单张右键不该出现「滑动对比」"
    assert s["parentChevron"], "两个父项右侧都要有 › 提示还有一层"
    for label in SUB_WANT + MASK_WANT:
        assert label not in s["main"], f"「{label}」应该只在二级里"
    print(f"    ✓ 主菜单：{s['main']}", flush=True)
    shot(page, outdir, "01-menu-main.png")


def check_submenu(page, outdir: Path) -> None:
    print("  [2/6] 悬停「图片基础操作」展开二级（七项齐全，位置贴右侧）", flush=True)
    p = item_center(page, "图片基础操作")
    hover(page, p["x"], p["y"])
    s = wait_snap(page, lambda x: x["subOpen"], what="悬停没展开二级")
    assert s["sub"] == SUB_WANT, f"二级项不对：{s['sub']}"
    mr, sr = s["menuRect"], s["subRect"]
    assert sr["l"] >= mr["r"] - 2, f"二级没贴在菜单右侧：menu={mr} sub={sr}"
    assert sr["r"] <= s["vw"] and sr["t"] >= 0 and sr["b"] <= s["vh"], f"二级越界：{sr} / {s}"
    print(f"    ✓ 二级：{s['sub']}；位置 left={sr['l']}（菜单右边 {mr['r']}）", flush=True)
    shot(page, outdir, "02-menu-sub.png")

    print("  [3/6] 悬停「AI 图像工具」同一块面板换成三项", flush=True)
    p = item_center(page, "AI 图像工具")
    hover(page, p["x"], p["y"])
    s = wait_snap(page, lambda x: x["sub"] == MASK_WANT, what="「AI 图像工具」二级没换成蒙版三项")
    assert s["subOpen"] and s["menuOpen"], f"换父项后两级都该开着：{s}"
    for label in SUB_WANT:
        assert label not in s["sub"], f"「{label}」不该留在蒙版二级里：{s['sub']}"
    mr, sr = s["menuRect"], s["subRect"]
    assert sr["l"] >= mr["r"] - 2, f"蒙版二级没贴在菜单右侧：menu={mr} sub={sr}"
    print(f"    ✓ 二级已换成：{s['sub']}", flush=True)
    shot(page, outdir, "03-menu-mask.png")


def check_actions(page, outdir: Path) -> None:
    print("  [4/6] 二级项真的调到对应模块（桩接管 __mt / __maskstudio）", flush=True)
    node_id = page.eval("(() => {const n=window.__h3.state.nodes.slice(-1)[0];return n&&n.id;})()")
    # 上一节停在「AI 图像工具」的二级上，先切回「图片基础操作」再点
    p = item_center(page, "图片基础操作")
    hover(page, p["x"], p["y"])
    wait_snap(page, lambda x: x["sub"] == SUB_WANT, what="切回「图片基础操作」二级没展开")
    c = item_center(page, "水平翻转", SUB_SCOPE)
    left_click(page, c["x"], c["y"])
    time.sleep(0.25)
    s = page.eval(SNAP)
    assert s["calls"] == ["flip-h", node_id], f"水平翻转没调到 __mt.runImageOp：{s['calls']} / {node_id}"
    assert not s["menuOpen"] and not s["subOpen"], f"点完二级应该两级都收：{s}"
    print(f"    ✓ 水平翻转 → __mt.runImageOp('{node_id}', 'flip-h')，菜单已收起", flush=True)

    # 再验一项走 crop 通道的
    c = center_of(page, ".h3-node img")
    right_click(page, c["x"], c["y"])
    wait_snap(page, lambda x: x["menuOpen"], what="第二次菜单没弹出来")
    p = item_center(page, "图片基础操作")
    hover(page, p["x"], p["y"])
    wait_snap(page, lambda x: x["subOpen"], what="第二次二级没展开")
    crop = item_center(page, "裁剪图片…", SUB_SCOPE)
    left_click(page, crop["x"], crop["y"])
    time.sleep(0.25)
    calls = page.eval("window.__calls")
    assert calls == ["crop", node_id], f"裁剪没调到 __mt.crop：{calls}"
    print(f"    ✓ 裁剪图片… → __mt.crop('{node_id}')", flush=True)

    # 二级项的闭包必须绑「这一次」右键的节点，不能缓存上一份（换 id 再开一次验）
    page.eval("document.querySelector('.h3-node').setAttribute('data-id','img_probe_B')")
    c = center_of(page, ".h3-node img")
    right_click(page, c["x"], c["y"])
    wait_snap(page, lambda x: x["menuOpen"], what="换节点后菜单没弹出来")
    p = item_center(page, "图片基础操作")
    hover(page, p["x"], p["y"])
    wait_snap(page, lambda x: x["subOpen"], what="换节点后二级没展开")
    crop = item_center(page, "向右旋转 90°", SUB_SCOPE)
    left_click(page, crop["x"], crop["y"])
    time.sleep(0.25)
    calls = page.eval("window.__calls")
    assert calls == ["rot-r", "img_probe_B"], f"二级项绑到了旧节点：{calls}"
    print("    ✓ 换节点后二级项跟着换（rot-r → img_probe_B）", flush=True)

    # 蒙版三项 → __maskstudio.open(id, mode)，mode 与标题一一对应
    for label, mode in (("局部重绘…", "inpaint"), ("元素移除…", "remove"), ("扩图画板…", "outpaint")):
        c = center_of(page, ".h3-node img")
        right_click(page, c["x"], c["y"])
        wait_snap(page, lambda x: x["menuOpen"], what=f"{label}：菜单没弹出来")
        p = item_center(page, "AI 图像工具")
        hover(page, p["x"], p["y"])
        wait_snap(page, lambda x: x["sub"] == MASK_WANT, what=f"{label}：蒙版二级没展开")
        item = item_center(page, label, SUB_SCOPE)
        left_click(page, item["x"], item["y"])
        time.sleep(0.25)
        s = page.eval(SNAP)
        assert s["calls"] == ["studio", mode, "img_probe_B"], \
            f"「{label}」没调到 __maskstudio.open：{s['calls']}"
        assert not s["menuOpen"] and not s["subOpen"], f"点完「{label}」两级都该收：{s}"
        print(f"    ✓ {label} → __maskstudio.open('img_probe_B', '{mode}')", flush=True)

    # 放大在「图片基础操作」二级里（2026-11-22 用户：「图片放大放到这个工具中」），
    # 点了先开站内选档弹层：第 0 档「×4 快速放大」就是原来的 ESRGAN 直接跑，
    # 后三档才走 VOSR2+SeedVR2。这里选第 0 档，验它确实回到 __maskstudio.upscale。
    c = center_of(page, ".h3-node img")
    right_click(page, c["x"], c["y"])
    wait_snap(page, lambda x: x["menuOpen"], what="放大：菜单没弹出来")
    p = item_center(page, "图片基础操作")
    hover(page, p["x"], p["y"])
    wait_snap(page, lambda x: x["sub"] == SUB_WANT, what="放大：二级没展开")
    up = item_center(page, "放大图片…", SUB_SCOPE)
    left_click(page, up["x"], up["y"])
    time.sleep(0.35)
    pick = page.eval("(() => {const b=[...document.querySelectorAll('.cdlg-item b')]"
                     ".find(x=>((x.textContent)||'').trim()==='×4 快速放大');"
                     "if(!b) return null; const r=b.getBoundingClientRect();"
                     "return {x: r.left + r.width/2, y: r.top + r.height/2};})()")
    assert pick, "「放大图片…」没开选档弹层（或没有「×4 快速放大」这一档）"
    left_click(page, pick["x"], pick["y"])
    time.sleep(0.25)
    s = page.eval(SNAP)
    assert s["calls"] == ["upscale", "img_probe_B"], f"放大没调到 __maskstudio.upscale：{s['calls']}"
    assert not s["menuOpen"] and not s["subOpen"], "点完放大两级都该收"
    print("    ✓ 放大图片…（×4 快速放大）→ __maskstudio.upscale('img_probe_B')", flush=True)


def walk_pointer(page, a: dict, b: dict, steps: int = 14, pause: float = 0.05):
    """从 a 直线走到 b，边走边看二级还在不在。返回中途失效的那一步，全程正常返回 None。"""
    for i in range(1, steps + 1):
        x = a["x"] + (b["x"] - a["x"]) * i / steps
        y = a["y"] + (b["y"] - a["y"]) * i / steps
        mouse(page, "mouseMoved", x, y)
        time.sleep(pause)
        s = page.eval(SNAP)
        if not s["subOpen"] or not s["menuOpen"]:
            return i, round(x), round(y), s["sub"]
    return None


def check_pointer_path(page, outdir: Path) -> None:
    """真实鼠标轨迹：斜穿主菜单去二级项。

    2026-11-21 用户「二级菜单没办法选到」就是这条路径失效：父项下面还有好几行，
    鼠标斜着划过去会扫到它们，原实现立刻 hideSub()/openSub()，手没到面板就没了、
    或者内容被换成另一个父项的子项（同一坐标上变成别的功能，点下去就是误操作）。
    所以这一段必须用「连续多步 mouseMoved」验，不能直接跳到二级项中心。
    """
    print("  [5/6] 真实轨迹：斜穿主菜单去二级，中途不消失、内容不被换", flush=True)
    node_id = page.eval("document.querySelector('.h3-node').getAttribute('data-id')")
    cases = (("图片基础操作", "水平翻转", SUB_WANT, ["flip-h", node_id]),
             ("AI 图像工具", "扩图画板…", MASK_WANT, ["studio", "outpaint", node_id]))
    for n, (parent, target, want, expect) in enumerate(cases, 1):
        c = center_of(page, ".h3-node img")
        right_click(page, c["x"], c["y"])
        wait_snap(page, lambda x: x["menuOpen"], what=f"{parent}：菜单没弹出来")
        p = item_center(page, parent)
        hover(page, p["x"], p["y"])
        wait_snap(page, lambda x: x["sub"] == want, what=f"{parent}：二级没展开")
        tgt = item_center(page, target, SUB_SCOPE)
        lost = walk_pointer(page, p, tgt)
        assert lost is None, f"「{parent} → {target}」走到第 {lost[0]}/14 步就失效：{lost}"
        s = page.eval(SNAP)
        assert s["sub"] == want, f"走到「{target}」时面板被换成了：{s['sub']}"
        print(f"    ✓ 走到「{target}」（14 步斜穿）面板仍是原生七项/三项，点得动", flush=True)
        shot(page, outdir, f"04-pointer-path-{n}.png")   # 指针停在二级项上时的证据
        left_click(page, tgt["x"], tgt["y"])
        time.sleep(0.25)
        calls = page.eval("window.__calls")
        assert calls == expect, f"「{target}」点下去调错了：{calls}（期望 {expect}）"
        print(f"    ✓ {target} → __calls = {expect}", flush=True)


def check_edge_flip(page, outdir: Path) -> None:
    print("  [6/6] 贴右缘时二级向左翻 + Esc 一次收两级", flush=True)
    # 翻边是 open()/openSub() 的几何，直接用真 DOM 造一个贴右缘的落点：
    # 画布有 pan/zoom，另建节点再算屏幕坐标不稳，这里只跳过 contextmenu 事件本身
    # （事件链路已在 [1]~[3] 验过）。
    page.eval("(() => {const c=document.querySelector('.h3-node');"
              "const im=c.querySelector('img');"
              "window.__nicx.close();"
              "window.__nicx.open(innerWidth - 40, 380, {card:c, img:im});})()")
    s = wait_snap(page, lambda x: x["menuOpen"], what="右缘菜单没弹出来")
    p = item_center(page, "图片基础操作")
    hover(page, p["x"], p["y"])
    s = wait_snap(page, lambda x: x["subOpen"], what="右缘二级没展开")
    mr, sr = s["menuRect"], s["subRect"]
    assert mr["r"] >= s["vw"] - 20, f"菜单本身没贴到右缘：{mr} / vw={s['vw']}"
    assert sr["r"] <= mr["l"] + 2, f"右侧放不下时二级应翻到左边：menu={mr} sub={sr}"
    assert sr["l"] >= 0 and sr["r"] <= s["vw"], f"翻边后仍越界：{sr}"
    print(f"    ✓ 二级已翻到左侧：sub.right={sr['r']} ≤ menu.left={mr['l']}", flush=True)
    shot(page, outdir, "05-menu-sub-flip.png")

    page.send("Input.dispatchKeyEvent", type="keyDown", key="Escape", code="Escape",
              windowsVirtualKeyCode=27, nativeVirtualKeyCode=27)
    page.send("Input.dispatchKeyEvent", type="keyUp", key="Escape", code="Escape",
              windowsVirtualKeyCode=27, nativeVirtualKeyCode=27)
    wait_snap(page, lambda x: not x["menuOpen"] and not x["subOpen"],
              timeout=5, what="Esc 没收起两级菜单")
    print("    ✓ Esc 之后两级都收起了", flush=True)


REAL_OP = """(() => new Promise((resolve) => {
  /* 挑一张「state 里还在、DOM 里也还在」的图卡：前几段删过探针节点，
     querySelector('.h3-node') 可能拿到残留 DOM（id 已不在 state 里）。 */
  const h = window.__h3;
  const live = (h.state.nodes || []).filter((n) => document.getElementById('n_' + n.id));
  const id = (live[live.length - 1] || {}).id || '';
  const before = h.state.nodes.length;
  window.__mt = window.__mtReal;
  window.__mt.runImageOp(id, 'flip-h').then((node) => {
    setTimeout(() => {
      const t = document.querySelector('.nd-ctx-toast');
      resolve({before: before, after: window.__h3.state.nodes.length,
               label: (node && node.name) || '', id: (node && node.id) || '',
               toast: t ? t.textContent : ''});
    }, 300);
  });
}))()"""


def check_real_tools(page) -> None:
    """前六段都把 __mt 打桩，只能证明菜单路由对；这一段用真模块跑一次翻转，
    验「点了真的出图」。2026-11-21 的 out 作用域 bug 就是这么漏过去的。"""
    print("  [7/7] 真模块跑一次「水平翻转」（不打桩）", flush=True)
    r = page.eval(REAL_OP)
    assert r["after"] == r["before"] + 1, f"翻转没生成新节点：{r}"
    assert r["label"] == "水平翻转", f"派生节点名字不对：{r}"
    assert not r["toast"] or "处理失败" not in r["toast"], f"翻转报了错：{r['toast']}"
    print(f"    ✓ 水平翻转 → 新节点「{r['label']}」（{r['before']} → {r['after']}），无报错", flush=True)


def run(headed: bool, outdir: Path) -> int:
    port = free_port()
    server = start_server(port)
    base = f"http://{cdp.LOOPBACK}:{port}"
    try:
        with cdp.Browser.launch(headless=not headed) as browser:
            page = browser.new_page()
            page.send("Network.enable")
            prepare(page, base)
            check_main_menu(page, outdir)
            check_submenu(page, outdir)
            check_actions(page, outdir)
            check_pointer_path(page, outdir)
            check_edge_flip(page, outdir)
            check_real_tools(page)
            # /api/media-size 只认 /assets/…；探针贴的是仓库里的 /static 图，
            # 这条 404 是夹具口径，不是菜单的问题。
            errs = [e for e in browser.console_errors
                    if "favicon" not in e.lower() and "media-size" not in e.lower()]
            if errs:
                print(f"  ⚠ 控制台报错 {len(errs)} 条（前 3）：{errs[:3]}", flush=True)
            print("\n  ✅ 图片右键菜单（图片基础操作 / AI 图像工具）七个检查全过", flush=True)
            return 0
    except AssertionError as exc:
        print(f"\n  ❌ 断言失败：{exc}", flush=True)
        return 1
    finally:
        try:
            server.should_exit = True
        except Exception:
            pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="CDP 图片右键菜单（两级 + 蒙版工作室路由）验证")
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    outdir = Path(args.out) if args.out else Path(tempfile.mkdtemp(prefix="cdp-imgmenu-"))
    outdir.mkdir(parents=True, exist_ok=True)
    print(f"证据目录：{outdir}\n", flush=True)
    raise SystemExit(run(args.headed, outdir))
