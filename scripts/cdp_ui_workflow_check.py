"""用真实 UI 交互跑工作流：加节点 → 选模型 → 上传参考 → 写提示词 → 点生成。

为什么不用 `cdp_cloud_workflow_check.py` 那条路：那个脚本直接往 `state.nodes` 里推
素材节点、再调 `window.__nd.runHost()`，等于绕过界面自己拼了一套参数。结果是参考图 /
锚点源视频由脚本常量决定，界面上真正会发生的事（挂错、漏挂、模型吃不吃素材）全测不到。

这里每个动作都落在真实控件上：
  · 顶部「添加节点」 → `.h3-createmenu [data-new=video|image-gen]`
  · 模型 pill `[data-act=model]` → 菜单 `button[data-id="<model id>"]`
  · 上传 `[data-nd=upload]` 打开的文件框 → DOM.setFileInputFiles（和手选文件同一条
    change 事件，不是 JS 造 File）
  · 提示词 `textarea.nd-prompt` → Input.insertText（真键盘事件）
  · 生成 `[data-nd=run]` → 真实点击

用法：
    python scripts/cdp_ui_workflow_check.py --flow vid-t2v --image 某张图.png
    python scripts/cdp_ui_workflow_check.py --flow vid-anchor --image a.png --video b.mp4
    python scripts/cdp_ui_workflow_check.py --flow img-t2i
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
for _p in (ROOT, ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import cdp  # noqa: E402

BASE = os.environ.get("SIMPLE_BASE") or "http://127.0.0.1:3200"
CHANNEL = os.environ.get("TEST_CHANNEL") or "ch-1"

# 探针提示词：有正脸、有嘴部、有侧光、有推镜，不放烟雾雨雪这类持续飘散元素
PROMPT = os.environ.get("TEST_PROMPT") or (
    "一位穿深灰毛衣的年轻女子坐在木窗前低头翻书，午后侧光勾出侧脸轮廓，镜头缓慢推近")


def api(path: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(
        BASE + path,
        data=None if body is None else json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="GET" if body is None else "POST")
    with urllib.request.urlopen(req, timeout=25) as res:
        return json.load(res)


# ------------------------------- 真实交互原语 -------------------------------

def center(page, selector: str, timeout: float = 12.0) -> tuple[float, float]:
    """等到元素可见，返回它中心的视口坐标（CSS 像素）。"""
    js = """(sel => {
      const el = document.querySelector(sel);
      if (!el) return null;
      el.scrollIntoView({block: 'center', inline: 'center'});
      const r = el.getBoundingClientRect();
      if (r.width < 2 || r.height < 2) return null;
      return [r.x + r.width / 2, r.y + r.height / 2];
    })(%s)""" % json.dumps(selector)
    deadline = time.time() + timeout
    while time.time() < deadline:
        pos = page.eval(js)
        if pos:
            return float(pos[0]), float(pos[1])
        time.sleep(0.15)
    raise RuntimeError("找不到可点元素：%s" % selector)


def click(page, selector: str, timeout: float = 12.0, settle: float = 0.35) -> None:
    """在元素中心派发真实的 mousePressed / mouseReleased。"""
    x, y = center(page, selector, timeout)
    page.send("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
    page.send("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y,
              button="left", buttons=1, clickCount=1)
    page.send("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y,
              button="left", buttons=0, clickCount=1)
    time.sleep(settle)


def dblclick(page, x: float, y: float) -> None:
    """在视口坐标上派发真实双击（Chromium 依 clickCount=2 合成 dblclick）。"""
    page.send("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
    for count in (1, 2):
        page.send("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y,
                  button="left", buttons=1, clickCount=count)
        page.send("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y,
                  button="left", buttons=0, clickCount=count)
    time.sleep(0.3)


def type_text(page, selector: str, text: str, clear: bool = True) -> None:
    """聚焦输入框后逐字插入（真 input 事件，不是直接赋 value）。"""
    click(page, selector)
    if clear:
        page.send("Input.dispatchKeyEvent", type="keyDown", key="a",
                  code="KeyA", modifiers=2, windowsVirtualKeyCode=65)
        page.send("Input.dispatchKeyEvent", type="keyUp", key="a",
                  code="KeyA", modifiers=2, windowsVirtualKeyCode=65)
        page.send("Input.dispatchKeyEvent", type="keyDown", key="Backspace",
                  code="Backspace", windowsVirtualKeyCode=8)
        page.send("Input.dispatchKeyEvent", type="keyUp", key="Backspace",
                  code="Backspace", windowsVirtualKeyCode=8)
        time.sleep(0.1)
    page.send("Input.insertText", text=text)
    time.sleep(0.2)


def upload(page, paths: list[Path], timeout: float = 90.0) -> None:
    """把本地文件塞进节点的上传框（与手动选文件同一条 change 事件）。"""
    from pathlib import Path as _P
    before = page.eval("window.__h3.state.nodes.filter(n => n.nodeKind === 'asset').length")
    page.send("DOM.enable")
    doc = page.send("DOM.getDocument", depth=-1, pierce=False)
    node = page.send("DOM.querySelector", nodeId=doc["root"]["nodeId"],
                     selector="input[type=file]")
    if not node.get("nodeId"):
        raise RuntimeError("页面上没有 input[type=file]（坞没建出来？）")
    page.send("DOM.setFileInputFiles",
              files=[str(_P(p).resolve()) for p in paths],
              nodeId=node["nodeId"])
    # 等上传落地：素材节点数变多，或错误行冒出来
    deadline = time.time() + timeout
    while time.time() < deadline:
        now = page.eval("window.__h3.state.nodes.filter(n => n.nodeKind === 'asset').length")
        if now > before:
            time.sleep(0.6)   # 等连线与重绘收尾
            return
        time.sleep(0.3)
    raise RuntimeError("上传后没等到素材节点（可能被拒：格式/大小/鉴权）")


def pick_model(page, model_id: str) -> None:
    """点模型 pill → `#customModelMenu` → 切到「全部」→ 搜模型 id → 点目标行。

    pill 首点可能被坞的接管吞掉，重试到菜单真开为止；页签默认落在节点产物类型上，
    目标模型不一定在那一页，所以先切「全部」再用搜索框收窄（都是真实输入）。
    """
    for _ in range(3):
        click(page, '.nd-nd[data-act="model"], .nd-nd[data-act="wf"]', settle=0.6)
        if page.eval("!!document.getElementById('customModelMenu')"):
            break
    page.wait_for("!!document.querySelector('.cmm-row button[data-id]')", timeout=25)
    if page.eval("!!document.querySelector('[data-cmm-tab]')"):
        click(page, '[data-cmm-tab=""]', settle=0.3)
    if page.eval("!!document.getElementById('cmmSearch')"):
        type_text(page, "#cmmSearch", model_id)
        time.sleep(0.6)
    page.wait_for('!!document.querySelector(\'button[data-id="%s"]\')' % model_id, timeout=15)
    click(page, 'button[data-id="%s"]' % model_id, timeout=10)
    page.wait_for("!document.getElementById('customModelMenu')", timeout=8)
    # 节点上留的字段因模型类型而异：接入模型写 customModel.id，内置/本地工具写
    # workflow 或 imageModel（pickModel 的三个分支），不能只认一个。
    got = page.eval("""(() => {
      const n = window.__h3.state.nodes.slice(-1)[0] || {};
      return {model: (n.customModel && n.customModel.id) || '', wf: n.workflow || '',
              img: n.imageModel || ''};
    })()""")
    if not (got.get("model") or got.get("wf") or got.get("img")):
        raise RuntimeError("选完模型节点上什么都没写：%s" % got)
    time.sleep(0.3)
    return got


# -------------------------------- 流程编排 --------------------------------

def new_canvas(title: str) -> str:
    return api("/api/canvases", {"title": title, "icon": "🧪", "kind": "h3"})["canvas"]["id"]


def add_node(page, kind: str, at: tuple[float, float]) -> str:
    """双击画布空白处 → `.h3-createmenu` → 选节点类型（就是用户双击建节点那条路）。

    建完要再点一下节点本身：新建时坞虽然已经出现，但 `ndState.host` 还没绑上，
    此时点模型 pill / 生成按钮都会被 handler 里的 `if (!n) return` 静默丢掉。
    """
    dblclick(page, at[0], at[1])
    page.wait_for("!!document.querySelector('.h3-createmenu [data-new]')", timeout=10)
    click(page, '.h3-createmenu [data-new="%s"]' % kind)
    time.sleep(0.9)
    nid = page.eval("(window.__h3.state.nodes.slice(-1)[0] || {}).id || ''")
    if not nid:
        raise RuntimeError("建节点失败：state 里没有新节点")
    click(page, '.h3-node[data-id="%s"]' % nid, settle=0.7)
    page.wait_for("!!document.querySelector('.nd-nd[data-act=\"model\"], .nd-nd[data-act=\"wf\"]')",
                   timeout=15)
    return nid


def node_snapshot(page, nid: str) -> dict:
    """读某个节点的产物状态（只认这一个节点，别拿画布上别人的产物冒充）。"""
    return page.eval("""(() => {
      const n = (window.__h3.state.nodes || []).find(x => x.id === %s);
      if (!n) return {gone: true};
      const seg = (n.segments || [])[0] || {};
      const pick = it => (typeof it === 'string' ? it
                          : (it && (it.url || it.path || it.src)) || '');
      const imgs = (n.images || []).map(pick).filter(Boolean);
      return {imgs: imgs.length, url: n.url || seg.result || seg.resultUrl || '',
              last: imgs[imgs.length - 1] || '', err: n.runError || '',
              running: !!window.__h3.state.running,
              toast: ((document.querySelector('#toast .err, .toast.err') || {}).innerText || '').slice(0, 200)};
    })()""" % json.dumps(nid))


def wait_result(page, nid: str, base: dict, timeout: float) -> dict:
    """等这次自己建的节点出产物：图片落 `images`，视频落 `segments[i].result`。"""
    deadline = time.time() + timeout
    t0 = time.time()
    while time.time() < deadline:
        snap = node_snapshot(page, nid)
        grown = snap.get("imgs", 0) > base.get("imgs", 0)
        changed = bool(snap.get("url")) and snap.get("url") != base.get("url")
        if grown or changed:
            # 优先取 images 里新增的那张：`n.url` 会被「最新落盘文件」之类的外部动作改掉，
            # 实测取到过同机另一条流水线写的 upscale 产物。
            return {"ok": True, "ms": int((time.time() - t0) * 1000),
                    "url": snap.get("last") or snap.get("url")}
        if snap.get("err") or (snap.get("toast") and not snap.get("running")):
            return {"ok": False, "ms": int((time.time() - t0) * 1000),
                    "error": (snap.get("err") or snap.get("toast"))[:300]}
        time.sleep(1.0)
    return {"ok": False, "ms": int((time.time() - t0) * 1000), "error": "超时没有产物"}


def run_flow(page, flow: str, image: Path | None, video: Path | None,
             model: str, prompt: str, timeout: float) -> dict:
    kind = "image-gen" if flow.startswith("img") else "video"
    nid = add_node(page, kind, (560.0, 380.0))
    picked = pick_model(page, model)
    # 顺序有讲究：先写提示词，再上传。上传会新建素材节点并把焦点抢过去，
    # 那时生成节点的坞已经不在，`textarea.nd-prompt` 直接找不到。
    type_text(page, "textarea.nd-prompt", prompt)
    files = [p for p in (image, video) if p]
    for one in files:
        # 每次只塞一个文件：upload 的 change 处理按当前选中节点走，批量塞容易只落第一张
        upload(page, [one])
    if files:
        click(page, '.h3-node[data-id="%s"]' % nid, settle=0.6)
        page.wait_for("!!document.querySelector('[data-nd=\"run\"]')", timeout=10)
    base = node_snapshot(page, nid)
    click(page, '[data-nd="run"]', settle=0.5)
    res = wait_result(page, nid, base, timeout)
    res["model"] = model
    res["picked"] = picked
    res["node"] = nid
    res["files"] = [p.name for p in files]
    res["prompt"] = prompt
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--flow", default="vid-t2v",
                    choices=["img-t2i", "vid-t2v", "vid-anchor"])
    ap.add_argument("--model", default="")
    ap.add_argument("--image", default="")
    ap.add_argument("--video", default="")
    ap.add_argument("--prompt", default=PROMPT)
    ap.add_argument("--timeout", type=float, default=420.0)
    ap.add_argument("--canvas", default="", help="复用已有画布 id")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    default_model = {"img-t2i": "builtin/qwen21-turbo-t2i",
                     "vid-t2v": "custom/h3-t2v",
                     "vid-anchor": "builtin/h3-anchor"}[args.flow]
    model = args.model or default_model
    image = Path(args.image) if args.image else None
    video = Path(args.video) if args.video else None
    if args.flow == "vid-t2v" and not image:
        raise SystemExit("vid-t2v 要 --image 给一张参考图（真实走上传）")
    if args.flow == "vid-anchor" and not (image and video):
        raise SystemExit("vid-anchor 要 --image 和 --video（锚点接续的上游片段）")

    cid = args.canvas or new_canvas("UI 真交互测试 " + time.strftime("%m-%d %H:%M"))
    print("画布：%s/h3/%s" % (BASE, cid))
    with cdp.Browser.launch(headless=not args.headed) as browser:
        page = browser.new_page(viewport=(1600, 1000))
        page.goto("%s/h3/%s" % (BASE, cid))
        page.wait_for("!!window.__h3 && window.__h3.state", timeout=40)
        res = run_flow(page, args.flow, image, video, model, args.prompt, args.timeout)
        page.shot(str(ROOT / ("data/tmp/ui_flow_%s.png" % args.flow)))
    print(json.dumps(res, ensure_ascii=False, indent=1))
    out = Path(args.out) if args.out else ROOT / ("data/tmp/ui_flow_%s.json" % args.flow)
    out.write_text(json.dumps({"canvas": cid, "flow": args.flow, **res},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    print("报告：%s" % out)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
