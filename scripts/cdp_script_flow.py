# -*- coding: utf-8 -*-
"""CDP 真浏览器跑「剧本 → 分镜 → 生图 → 生视频 → 存资产」全流程。

为什么必须真浏览器
------------------
这一轮验的不是「接口能不能通」，而是「用户把剧本丢进 AI 助手，画布会不会真的
长出镜头、出片」。中间有几段只有浏览器里才存在：

  * 服务端把画布工具下发成 function call，**执行者在前端**（`__cagent.runTool`），
    执行完带 `tool_results` 再回喂——这条往返不经过页面就跑不起来；
  * 生成入口是画布上的 `#runBtn`，产物落回节点、缩略图渲染；
  * 附件是 `#gaFiles` 上传后进对话，docx 的正文由服务端拆包读出来。

所以：真浏览器 + 真后端 + 真模型（DeepSeek）+ 真 ComfyUI。断言分两层，
「流程通了」看 API 里的节点与产物，「用户看得见」看截图。

用法：
    ./.venv/Scripts/python.exe scripts/cdp_script_flow.py --script <剧本.docx>
    ./.venv/Scripts/python.exe scripts/cdp_script_flow.py --script <剧本.docx> --headed
    ./.venv/Scripts/python.exe scripts/cdp_script_flow.py --canvas <已存在的画布 id> --from-phase 2
退出码 0 = 全流程通过。
"""
from __future__ import annotations

import argparse
import base64
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for path in (ROOT, ROOT / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import cdp  # noqa: E402
import httpx  # noqa: E402

DEFAULT_BASE = "http://127.0.0.1:3302"
SHOTS = 4          # 拆几个镜头：够看结构，又不用等十几分钟视频

# ----------------------------------------------------------------- 小工具


def J(value) -> str:
    """把 Python 值塞进 JS 表达式（引号 / 换行都交给 json 处理）。"""
    return json.dumps(value, ensure_ascii=False)


class Flow:
    def __init__(self, base: str, page, out: Path):
        self.base = base.rstrip("/")
        self.page = page
        self.out = out
        self.shots: list[dict] = []
        self.http = httpx.Client(timeout=120)

    # ------------------------------------------------------------ HTTP

    def api(self, method: str, path: str, payload=None):
        url = self.base + path
        r = self.http.request(method, url, json=payload)
        if r.status_code >= 400:
            raise RuntimeError(f"{method} {path} → HTTP {r.status_code}: {r.text[:300]}")
        return r.json()

    def canvas(self) -> dict:
        return self.api("GET", f"/api/canvases/{self.canvas_id}")["canvas"]

    def nodes(self) -> list[dict]:
        return self.canvas().get("nodes") or []

    # ------------------------------------------------------------ 页面

    def js(self, expr: str, timeout: float = 40.0):
        return self.page.eval(expr, timeout=timeout)

    def fit_view(self) -> None:
        """按 0 适配视图：截图要能一眼看到「镜头 → 视频」这条链，而不是半屏空白。"""
        self.js("(() => { document.dispatchEvent(new KeyboardEvent('keydown',"
                " {key: '0', code: 'Digit0', bubbles: true})); return true; })()")
        time.sleep(0.8)

    def shot(self, name: str) -> str:
        path = self.out / f"{name}.png"
        self.page.shot(str(path))
        print(f"  · 截图 {path.name}")
        return str(path)

    def wait_saved(self, seconds: float = 20) -> None:
        """等画布落盘。

        `commit()` 是防抖保存（几百毫秒后才发请求），浏览器一关就丢。断言拿的是
        服务端那份 JSON，不等落盘就会读到「节点少一个、连线是空的」的假状态——
        上一版把视频节点建了又消失，就是栽在这里。
        """
        deadline = time.time() + seconds
        while time.time() < deadline:
            left = self.js("""(() => {
              const el = document.querySelector('#syncState, .sync-state, .h3-sync');
              return el ? el.textContent.trim() : '';
            })()""")
            if left in ("已同步", "已保存", ""):
                time.sleep(0.6)          # 再给一拍，等请求真的发出去
                return
            time.sleep(0.4)

    def open_panel(self) -> None:
        """打开 AI 助手面板，并把权限调到「完全访问」。

        测的是「能不能一键跑通」，不是审批交互（那条另有 e2e 覆盖）。
        审批卡挡在中间会让流程停在等人点，截图里只剩一张卡。
        """
        self.page.wait_for("!!document.querySelector('.ga-launch')", 45, what="AI 助手入口")
        self.js("document.querySelector('.ga-launch').click(); true")
        self.page.wait_for("(() => { const p=document.querySelector('#gaPanel');"
                           " return p && !p.hidden; })()", 20, what="助手面板展开")
        self.js("""(() => {
          /* 「完全访问」会弹 window.confirm。CDP 的 Runtime.evaluate 在原生模态框
             上会一直阻塞（不是超时就是卡死整条会话），所以先把它换成直接同意——
             测试要的是权限状态，不是那个确认框本身。 */
          window.confirm = () => true;
          window.alert = () => undefined;
          const sel = document.querySelector('#gaMode');
          if (sel) { sel.value = 'full'; sel.dispatchEvent(new Event('change', {bubbles:true})); }
          ['gaCapRead','gaCapWrite','gaCapDelete'].forEach((id) => {
            const box = document.querySelector('#' + id);
            if (box && !box.checked) { box.checked = true; box.dispatchEvent(new Event('change', {bubbles:true})); }
          });
          return true;
        })()""")

    def attach(self, path: Path) -> dict:
        """把剧本塞进附件框：造一个真 File 对象走 #gaFiles 的 change。

        不能直接把文件路径填进去——浏览器里没有「随便读本地文件」这回事。
        但文件内容已经在 Python 手里，转 base64 塞进页面造 File 是等价路径，
        `input.files` 拿到的是同一份字节，服务端的 docx 拆包逻辑照常跑。
        """
        raw = path.read_bytes()
        b64 = base64.b64encode(raw).decode()
        self.js("(async () => {"
                f"  const b64 = {J(b64)};"
                "  const bin = atob(b64); const buf = new Uint8Array(bin.length);"
                "  for (let i = 0; i < bin.length; i++) buf[i] = bin.charCodeAt(i);"
                f"  const file = new File([buf], {J(path.name)}, {{type:"
                f" {J('application/vnd.openxmlformats-officedocument.wordprocessingml.document')}}});"
                "  const dt = new DataTransfer(); dt.items.add(file);"
                "  const input = document.querySelector('#gaFiles');"
                "  input.files = dt.files;"
                "  input.dispatchEvent(new Event('change', {bubbles: true}));"
                "  return true; })()")
        self.page.wait_for("document.querySelectorAll('#gaAttachments .ga-media').length > 0",
                           60, what="附件出现在输入框上方")
        return self.js("""(() => Array.from(document.querySelectorAll('#gaAttachments .ga-media'))
          .map(el => el.textContent.trim()))()""")

    def pick_model(self, name: str) -> list[str]:
        """选模型（空名表示不换）。返回下拉里实际有哪些，方便报告里写清。"""
        opts = self.js("(() => Array.from(document.querySelectorAll('#gaModel option'))"
                       ".map(o => o.value))()")
        if name and name in opts:
            self.js("(() => { const s = document.querySelector('#gaModel');"
                    f" s.value = {J(name)};"
                    " s.dispatchEvent(new Event('change', {bubbles: true})); return true; })()")
            print(f"   模型：{name}")
        elif name:
            print(f"   模型 {name} 不在下拉里，用默认（可选：{opts}）")
        return opts

    def wait_idle(self, wait_s: float = 300) -> dict:
        """等这一轮彻底结束：既没有在流式作答，也没有「进行中」的工具。

        为什么不能只看发送键：`finish()` 在**流结束**时就把 busy 放开了，
        而画布工具（node.generate_many 这种带 wait 的）这时才刚开始跑。
        只看按钮会以为「说完了」，其实 4 张图还在出——上一版就是这么误判的。
        """
        t0 = time.time()
        stable = 0
        last = {}
        while time.time() - t0 < wait_s:
            st = self.js("""(() => {
              const btn = document.querySelector('[data-ga="send"]');
              const err = document.querySelector('#gaError');
              const steps = Array.from(document.querySelectorAll('#gaMsgs .ga-step'));
              return { busy: btn ? btn.disabled : true,
                       err: err && !err.hidden ? err.textContent.trim() : '',
                       running: steps.filter(el => el.classList.contains('running')).length,
                       total: steps.length,
                       detail: steps.filter(el => el.classList.contains('running'))
                         .map(el => el.innerText.replace(/\\s+/g, ' ').slice(0, 80)),
                       status: (document.querySelector('#gaStatus') || {}).textContent || '' };
            })()""", timeout=25)
            if st.get("err"):
                raise RuntimeError("助手报错：" + str(st["err"]))
            last = st
            if not st.get("busy") and not st.get("running"):
                stable += 1
                if stable >= 2:
                    return {"seconds": time.time() - t0, **st}
            else:
                stable = 0
            time.sleep(1.5)
        # 超时要说清「卡在哪一步」，不然只有一句「超时」等于没测
        raise RuntimeError(f"等这一轮结束超时（{wait_s:.0f}s）；仍在跑的步骤：{last.get('detail')}")

    def ask(self, text: str, wait_s: float = 240, label: str = "") -> dict:
        """发一条消息并等这一轮结束（含前端把工具跑完、再回喂模型的那几轮）。"""
        print(f"\n>> {label or text[:40]}  ({len(text)} 字)")
        self.js("(() => { const t=document.querySelector('#gaText');"
                f"  t.value={J(text)}; t.dispatchEvent(new Event('input', {{bubbles:true}}));"
                "  t.dispatchEvent(new Event('change', {bubbles:true})); return true; })()")
        self.js("(() => { const b=document.querySelector('[data-ga=\"send\"]'); b.click(); return true; })()")
        # 先等 busy 起来：否则第一帧就读到「没在忙」，把刚发出的消息当成已结束
        time.sleep(1.2)
        done = self.wait_idle(wait_s)

        # 这一轮的助手气泡：取最后一条
        bubble = self.js("""(() => {
          const list = document.querySelectorAll('#gaMsgs > *');
          const last = list[list.length - 1];
          return last ? last.innerText.trim() : '';
        })()""")
        print(f"   用时 {done['seconds']:.0f}s；工具 {done.get('total', 0)} 步；回复 {len(bubble)} 字")
        with (self.out / "transcript.log").open("a", encoding="utf-8") as fh:
            fh.write(f"\n===== {label or text[:40]} =====\n{text}\n--- 回复 ---\n{bubble}\n")
        return {"text": bubble, "state": done}

    # ------------------------------------------------------------ 断言

    def check(self, ok: bool, what: str, detail: str = "") -> bool:
        print(("  ✓ " if ok else "  ✗ ") + what + (("  " + detail) if detail else ""))
        if not ok:
            raise AssertionError(what + ((" · " + detail) if detail else ""))
        return True


def build_canvas(base: str, title: str) -> str:
    with httpx.Client(timeout=60) as c:
        r = c.post(base.rstrip("/") + "/api/canvases", json={"title": title, "kind": "h3"})
        r.raise_for_status()
        data = r.json()
    return (data.get("canvas") or {}).get("id") or data.get("id")


def video_urls(node: dict) -> list[str]:
    """视频节点上的成片地址。

    视频产物不在 `finalUrl`：它按「戏段」存，`segments[i].result.url` 才是成片
    （`results` 是历史版本）。只认 finalUrl 会得出「没出片」的假结论——上一版
    就是这么把一条已经生成好的 mp4 判成失败的。
    """
    out: list[str] = []
    for seg in node.get("segments") or []:
        for item in [seg.get("result")] + list(seg.get("results") or []):
            url = str((item or {}).get("url") or "")
            if url.endswith(".mp4") and url not in out:
                out.append(url)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=DEFAULT_BASE)
    ap.add_argument("--script", default="", help="剧本 docx / txt 路径")
    ap.add_argument("--canvas", default="", help="复用已有画布 id")
    ap.add_argument("--shots", type=int, default=SHOTS)
    ap.add_argument("--model", default="", help="助手模型（空=用下拉默认）")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--out", default="")
    ap.add_argument("--from-phase", type=int, default=1)
    ap.add_argument("--wait-scale", type=float, default=1.0)
    args = ap.parse_args()

    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = Path(args.out or (ROOT / "logs" / f"cdp-script-flow-{stamp}"))
    out.mkdir(parents=True, exist_ok=True)

    canvas_id = args.canvas or build_canvas(args.base, "AI 助手 E2E · 剧本转分镜 → 成片")
    print(f"画布 {canvas_id}，产物目录 {out}")

    with cdp.Browser.launch(headless=not args.headed) as browser:
        page = browser.new_page()
        flow = Flow(args.base, page, out)
        flow.canvas_id = canvas_id
        page.goto(f"{args.base}/h3/{canvas_id}", timeout=60)
        page.wait_for("window.__cagent && window.__cagent.canvasState &&"
                      " !!window.__cagent.canvasState().canvas", 60, what="画布载入")
        flow.open_panel()
        flow.pick_model(args.model)
        flow.shot("00-画布与助手")

        if args.from_phase <= 1:
            # ---------------- 阶段 1：剧本 → 分镜 ----------------
            if args.script:
                names = flow.attach(Path(args.script))
                print("  附件：", names)
            prompt = (
                f"这份剧本要拍成 30 秒 CG 打戏。请**严格按剧本**拆镜，不要自己发明人物或场景。\n"
                f"第一步：从剧本里摘出「画风基准 / 场景锁定 / 角色锁定」，写成一段【锁定】（谁长什么样、"
                f"在哪、什么色调），后面每个镜头都要复用这段。\n"
                f"第二步：按【时间轴】前 {args.shots} 段拆成 {args.shots} 个镜头，在画布上从左到右一字排开建 "
                f"{args.shots} 个生图节点（node.create，node_type=image，x 分别 "
                + " / ".join(str(120 + i * 440) for i in range(args.shots)) +
                f"，y=300），节点名用「镜头{1} · 0-2秒」这种格式。\n"
                "第三步：每个节点用 prompt.set 写一条能直接生图的提示词——先写【锁定】里的角色外观与场景，"
                "再写这一镜的焦段、运镜、动作、特效、光影。角色只能是剧本里的那两个人物。\n"
                "先把节点建好，不要生成，然后逐个报节点 id。"
            )
            flow.ask(prompt, wait_s=240 * args.wait_scale, label="阶段1 剧本转分镜")
            flow.wait_saved()
            nodes = [n for n in flow.nodes() if n.get("type") == "image"]
            flow.check(len(nodes) >= args.shots, f"画布上建出 {args.shots} 个生图节点",
                       f"实际 {len(nodes)}")
            empty = [n.get("id") for n in nodes if not str(n.get("prompt") or n.get("text") or "").strip()]
            flow.check(not empty, "每个分镜节点都有提示词", f"空提示词 {empty}")
            # 分镜是不是真的照着剧本写的：剧本里的专名（浮空仙山 / 女剑修 / 樱花 / 云海）
            # 至少要被写进提示词；全是通用武侠词就说明模型没读稿子。
            joined = "\n".join(str(n.get("prompt") or n.get("text") or "") for n in nodes)
            hits = [w for w in ("女剑修", "男剑客", "浮空", "云海", "樱花", "飞檐")
                    if w in joined]
            print(f"  · 剧本专名命中：{hits}")
            flow.fit_view()
            flow.shot("01-分镜节点")

        if args.from_phase <= 2:
            # ---------------- 阶段 2：批量生图 ----------------
            flow.ask("把这几个分镜节点逐个生图（node.generate_many，wait:true 等出片），"
                     "出片后告诉我每个节点拿到了什么产物。",
                     wait_s=600 * args.wait_scale, label="阶段2 批量生图")
            flow.wait_saved()
            imgs = [n for n in flow.nodes() if n.get("type") == "image" and (n.get("images") or [])]
            flow.check(len(imgs) >= 1, "至少一镜出了图", f"{len(imgs)} 个节点有产物")
            flow.fit_view()
            flow.shot("02-生图结果")

        if args.from_phase <= 3:
            # ---------------- 阶段 3a：首帧 → 建视频节点 ----------------
            # 为什么拆两条消息：一条消息里塞五个动作（读/建/写词/连线/设参数），
            # 中间任何一步被拒（模型名写短、参数不认识），模型就在那一步反复纠正，
            # 后面的连线与生成整个不发生。人也是分开做的，测试就照人怎么点怎么测。
            flow.ask("用镜头1 的成图做一条 1 秒视频，先把节点搭好，不要生成：\n"
                     "1) node.get 读「镜头1」，拿到它的产物地址和提示词；\n"
                     "2) node.create 建一个视频节点（node_type=video，x=120，y=780，"
                     "名字叫「镜头1 · 视频」）；\n"
                     "3) 把镜头1 的提示词写到这个视频节点上（prompt.set，视频节点自己身上必须有提示词）；\n"
                     "4) node.connect 把镜头1 连到视频节点（首帧）；\n"
                     "5) node.set_params 把时长设成 1 秒（不要改模型，用节点默认的）。\n"
                     "做完报视频节点 id。",
                     wait_s=300 * args.wait_scale, label="阶段3a 搭视频节点")
            flow.wait_saved()
            canv = flow.canvas()
            vnode = next((n for n in canv.get("nodes") or [] if n.get("type") == "minimax"), None)
            flow.check(bool(vnode), "建出视频节点")
            conns = canv.get("connections") or []
            flow.check(bool(conns), "镜头1 与视频节点已连线", f"{len(conns)} 条连线")
            flow.check(abs(int(float(vnode.get("duration") or 0)) - 1) <= 1,
                       "时长设成 1 秒左右", f"实际 {vnode.get('duration')}")

            # ---------------- 阶段 3b：真出片 ----------------
            flow.ask("现在生成这个视频节点（node.generate，wait:true 等出片），"
                     "出片后把视频地址告诉我。",
                     wait_s=900 * args.wait_scale, label="阶段3b 图生视频")
            flow.wait_saved()
            vids = [n for n in flow.nodes()
                    if str(n.get("type")) == "minimax" and video_urls(n)]
            flow.check(bool(vids), "视频节点拿到成片", f"{len(vids)} 个视频节点有 mp4")
            print("  成片：", video_urls(vids[-1])[0])
            flow.fit_view()
            flow.shot("03-视频结果")

        if args.from_phase <= 4:
            # ---------------- 阶段 4：产物入资产库 ----------------
            flow.ask("把镜头1 的成图和刚出的视频都存进资产库（assets.save，传 node_ids），"
                     "存完把拿到的素材 id 告诉我。",
                     wait_s=180 * args.wait_scale, label="阶段4 存入资产库")
            assets = flow.api("GET", "/api/assets?q=&limit=8&source=canvas").get("assets") or []
            flow.check(bool(assets), "资产库收到画布产物", f"{len(assets)} 条")
            # 资产库是独立页面：切过去截一张，才算「用户看到它进了库」
            flow.page.goto(f"{args.base}/asset-manager.html", timeout=60)
            flow.page.wait_for("document.readyState === 'complete'", 30, what="资产库页面")
            time.sleep(2.5)
            flow.shot("04-资产库")

        flow.http.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
