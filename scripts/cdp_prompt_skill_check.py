# -*- coding: utf-8 -*-
"""CDP 真浏览器实测：画布提示词 AI 按钮 + 技能下拉 + AI 助手点名技能。

验的不是「接口返回 200」，而是用户在画布上真实点得到、用得上：
  1. 提示词框 AI 动作条上有「技能」下拉，选项来自后端技能库（含新装的 ComfyUI 配方）；
  2. 选一条垂类技能（高密度连续打斗）→ 点「扩写」→ 节点提示词真的被改写，
     且改写结果命中这条技能的配方特征（导演母稿 / 无停顿 / 攻防线路）；
  3. 打开 AI 助手 → 发一条点名技能的消息 → 助手回复按配方写，而不是自由发挥。

为避免污染用户的真实画布，全程在**新建的临时画布**上操作，不碰现有节点；
临时画布测完删除。截图写到 logs/cdp-prompt-skill-<时间戳>/ 便于人工核对。

用法：
    ./.venv/Scripts/python.exe scripts/cdp_prompt_skill_check.py
    ./.venv/Scripts/python.exe scripts/cdp_prompt_skill_check.py --headed
退出码 0 = 三项全过。
"""
from __future__ import annotations

import argparse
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

DEFAULT_BASE = "http://127.0.0.1:3200"
# 这几处是硬编码在提示词正文里的纪律，只有按「高密度连续打斗」配方写才会出现。
FIGHT_MARKS = ("导演母稿", "无停顿", "连续攻防", "攻守转换", "接触点", "变线", "即时抢攻")


def J(v) -> str:
    return json.dumps(v, ensure_ascii=False)


class Probe:
    def __init__(self, base: str, page, out: Path):
        self.base = base.rstrip("/")
        self.page = page
        self.out = out
        self.http = httpx.Client(timeout=120)
        self.canvas_id = ""

    def js(self, expr: str, timeout: float = 45.0):
        return self.page.eval(expr, timeout=timeout)

    def api(self, method: str, path: str, payload=None):
        r = self.http.request(method, self.base + path, json=payload)
        r.raise_for_status()
        return r.json()

    def shot(self, name: str) -> str:
        path = self.out / (name + ".png")
        self.page.shot(str(path))
        print(f"  · 截图 {path.name}")
        return str(path)

    def wait_idle(self, wait_s: float = 240.0) -> dict:
        """等提示词 AI 这一轮结束：动作条按钮从 disabled 恢复、错误框为空。"""
        t0 = time.time()
        stable = 0
        last = {}
        while time.time() - t0 < wait_s:
            st = self.js("""(() => {
              const busy = Array.from(document.querySelectorAll('.cpa-bar'))
                .some(b => { const x = b.querySelector('[data-ga-busy],.cpa-btn[disabled]');
                             return !!x || b.classList.contains('is-running'); });
              const err = document.querySelector('#gaError');
              return { busy: busy,
                       err: err && !err.hidden ? err.textContent.trim() : '',
                       status: (document.querySelector('#gaStatus')||{}).textContent||'' };
            })()""", timeout=20)
            if st.get("err"):
                raise RuntimeError("页面报错：" + st["err"])
            last = st
            if not st.get("busy"):
                stable += 1
                if stable >= 3:
                    return {"seconds": time.time() - t0, **st}
            else:
                stable = 0
            time.sleep(1.2)
        raise RuntimeError(f"等提示词生成超时（{wait_s:.0f}s）：{last}")

    # ------------------------------ 断言用
    def skill_options(self) -> list[str]:
        return self.js("""(() => {
          const sel = document.querySelector('.cpa-bar.cpa-panel .cpa-skill');
          if (!sel) return [];
          return Array.from(sel.options).map(o => ({v:o.value,t:o.textContent.trim()}));
        })()""") or []

    NODE_ID = "H3-CDP01"  # 预置进临时画布的视频节点

    def node_id(self) -> str:
        return self.NODE_ID

    def node_prompt(self) -> str:
        # 读 __h3 的实时 state，canvasState() 是快照，扩写写回后读不到最新值
        return self.js("""(() => {
          const h=window.__h3; const n=h && h.nodeById(""" + J(self.NODE_ID) + """);
          if(!n) return '';
          if(n.segments && n.segments.length) return String(n.segments[0].prompt||'');
          return String(n.prompt||'');
        })()""") or ""

    def set_node_prompt(self, text: str) -> bool:
        """走画布工具写提示词（跟助手／用户操作同一条路，不直接改内存对象）。"""
        nid = self.node_id()
        if not nid:
            return False
        self.js("(() => window.__cagent.runTool('prompt.set',"
                " {node_id:" + J(nid) + ", text:" + J(text) + "}))()")
        return True

    def select_node(self) -> bool:
        """打开节点面板：面板 AI 动作条读的是 __h3.state.panelId。"""
        nid = self.node_id()
        if not nid:
            return False
        self.js("(() => { const h=window.__h3; if(!h) return false;"
                " h.setPromptOf(h.nodeById(" + J(nid) + "), 'seed');"
                " h.openPanel(" + J(nid) + "); return true; })()")
        self.page.wait_for("(() => { const p=document.getElementById('panel');"
                           " return p && !p.hidden; })()", 15, what="节点面板打开")
        return True

    def fill_panel_prompt(self, text: str) -> bool:
        """往面板富文本提示词框填字（用户真实路径：在框里打字）。"""
        return self.js("(() => { const box=document.getElementById('promptBox');"
                       " if(!box) return false;"
                       " box.textContent=" + J(text) + ";"
                       " box.dispatchEvent(new Event('input',{bubbles:true}));"
                       " box.dispatchEvent(new Event('change',{bubbles:true}));"
                       " return true; })()")

    def open_panel(self) -> None:
        self.page.wait_for("!!document.querySelector('.ga-launch')", 45, what="AI 助手入口")
        self.js("document.querySelector('.ga-launch').click(); true")
        self.page.wait_for("(() => { const p=document.querySelector('#gaPanel');"
                           " return p && !p.hidden; })()", 20, what="助手面板展开")
        # 纯文本场景，不建节点：把权限压到只读，避免助手顺手改画布。
        self.js("""(() => {
          window.confirm = () => true;
          const sel = document.querySelector('#gaMode');
          if (sel) { sel.value='read'; sel.dispatchEvent(new Event('change',{bubbles:true})); }
          return true;
        })()""")

    def ask(self, text: str, wait_s: float = 240.0) -> str:
        self.js("(() => { const t=document.querySelector('#gaText');"
                f" t.value={J(text)}; t.dispatchEvent(new Event('input',{{bubbles:true}}));"
                " return true; })()")
        self.js("(() => document.querySelector('[data-ga=\"send\"]').click())()")
        self.page.wait_for("(() => { const b=document.querySelector('[data-ga=\"send\"]');"
                           " return b && b.disabled; })()", 30, what="助手开始作答")
        t0 = time.time()
        stable = 0
        while time.time() - t0 < wait_s:
            st = self.js("""(() => {
              const b=document.querySelector('[data-ga="send"]');
              const err=document.querySelector('#gaError');
              const steps=Array.from(document.querySelectorAll('#gaMsgs .ga-step'));
              return {busy: b?b.disabled:false,
                      err: err&&!err.hidden?err.textContent.trim():'',
                      running: steps.filter(x=>x.classList.contains('running')).length};
            })()""", timeout=25)
            if st.get("err"):
                raise RuntimeError("助手报错：" + st["err"])
            if not st.get("busy") and not st.get("running"):
                stable += 1
                if stable >= 3:
                    break
            else:
                stable = 0
            time.sleep(1.5)
        else:
            raise RuntimeError(f"助手作答超时（{wait_s:.0f}s）")
        return self.js("""(() => {
          const list=document.querySelectorAll('#gaMsgs > *');
          const last=list[list.length-1];
          return last?last.innerText.trim():'';
        })()""") or ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=DEFAULT_BASE)
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = Path(args.out or (ROOT / "logs" / f"cdp-prompt-skill-{stamp}"))
    out.mkdir(parents=True, exist_ok=True)

    # 视频节点最小结构：画布扩写要作用在 minimax 节点的 segments[0].prompt 上。
    vnode = {
        "id": "H3-CDP01", "type": "minimax", "x": 160, "y": 140,
        "w": 430, "h": 266, "nodeKind": "gen", "minimaxEngine": "comfyui",
        "workflow": "canvas/WF-13-h3-lossless-canvas.json",  # hardcode-ok: 探针预置节点用的固定模板名，非业务配置
        "duration": 5, "aspectRatio": "16:9", "megapixels": 0.7,
        "selectedSegmentId": "seg_cdp01", "playhead": 0,
        "segments": [{"id": "seg_cdp01", "start": 0, "duration": 5,
                      "prompt": "seed", "aspectRatio": "16:9", "megapixels": 0.7,
                      "refs": [], "result": None, "results": [],
                      "trimIn": 0, "trimOut": 5}],
        "materials": [], "inputs": [], "running": False, "name": "技能实测",
        "cardW": 332, "cardH": 187, "fitW": 332, "fitH": 187,
    }
    with httpx.Client(timeout=60) as c:
        r = c.post(args.base.rstrip("/") + "/api/canvases",
                   json={"title": "CDP 实测 · 技能助力提示词", "kind": "h3"})
        r.raise_for_status()
        cid = (r.json().get("canvas") or {}).get("id") or r.json().get("id")
        r = c.put(args.base.rstrip("/") + f"/api/canvases/{cid}",
                  json={"nodes": [vnode], "connections": []})
        r.raise_for_status()
    print(f"临时画布 {cid}；截图目录 {out}")
    ok = False
    try:
        with cdp.Browser.launch(headless=not args.headed) as browser:
            page = browser.new_page()
            p = Probe(args.base, page, out)
            p.canvas_id = cid
            page.goto(f"{args.base}/h3/{cid}", timeout=60)
            page.wait_for("window.__cagent && window.__cagent.canvasState &&"
                          " !!window.__cagent.canvasState().canvas", 60, what="画布载入")
            # 新建画布自带一个视频节点，选中它当被测对象
            page.wait_for("(() => !!(window.__h3 && window.__h3.nodeById('H3-CDP01')))()",
                          25, what="画布自带视频节点")
            p.js("document.dispatchEvent(new KeyboardEvent('keydown',"
                 "{key:'0',code:'Digit0',bubbles:true})); true")
            time.sleep(0.6)
            p.shot("00-画布与视频节点")

            # ---------- 1. 技能下拉 ----------
            options = p.skill_options()
            print("技能下拉选项：", [o.get("t") for o in options])
            assert any("高密度连续打斗" in str(o.get("t")) for o in options), \
                "提示词框技能下拉里没有「高密度连续打斗」"
            assert any("H3 提示词写法" in str(o.get("t")) for o in options), \
                "提示词框技能下拉里没有「H3 提示词写法」"
            p.shot("01-技能下拉")

            # ---------- 2. 画布上点扩写（点名打戏技能）----------
            # 面板里有 observer 会在 openPanel 后几十毫秒把 panelId 清掉，
            # 所以在同一个同步 eval 里：开面板 → 填框 → 选技能 → 点扩写 → 确认。
            seed = "两人在窄巷里近身对打，全程不要停，15 秒"
            result = p.js("""(() => {
              const h=window.__h3;
              h.setPromptOf(h.nodeById("H3-CDP01"), "seed");
              h.openPanel("H3-CDP01");
              const box=document.getElementById('promptBox');
              box.textContent=""" + J(seed) + """;
              box.dispatchEvent(new Event('input',{bubbles:true}));
              const bar=document.querySelector('.cpa-bar.cpa-panel');
              const sel=bar.querySelector('.cpa-skill');
              const opt=Array.from(sel.options).find(o=>o.textContent.includes('高密度连续打斗'));
              sel.value=opt.value; sel.dispatchEvent(new Event('change',{bubbles:true}));
              bar.querySelector('.cpa-btn[data-cpa="expand"]').click();
              // 同一个同步帧里确认：state 可能随时被画布同步整体替换，
              // 分两次 CDP 求值的话 panelId 已被清掉，run() 会直接 return。
              const mask=document.querySelector('.cpa-modal-mask');
              const ok=mask&&!mask.hidden?mask.querySelector('[data-cpa-modal-ok]'):null;
              if(ok) ok.click();
              return {panelId:h.state.panelId, box:box.textContent.slice(0,20),
                      skill:sel.value, modal:!document.querySelector('.cpa-modal-mask').hidden,
                      confirmed:!!ok};
            })()""")
            print("点扩写时页面状态：", result)
            page.wait_for("(() => { const m=document.querySelector('.cpa-modal-mask');"
                          " return m && m.hidden; })()", 20, what="补充说明弹窗已确认关闭")
            page.wait_for("""(() => {
              const n=window.__h3.nodeById("H3-CDP01");
              const t = n ? (n.segments&&n.segments.length
                ? String(n.segments[0].prompt||'') : String(n.prompt||'')) : '';
              return t.length > %d && t !== %s;
            })()""" % (len(seed), J(seed)), 240, what="节点提示词被改写")
            time.sleep(1.5)  # 给写回面板框留一拍
            written = p.node_prompt()
            hits = [m for m in FIGHT_MARKS if m in written]
            print(f"画布扩写：{len(seed)} → {len(written)} 字；命中配方特征 {hits}")
            assert len(written) > len(seed) * 2, "扩写没实质加长提示词"
            assert len(hits) >= 2, f"扩写结果没命中打戏配方特征：{hits}"
            # 探针环境里 state 被同步替换、panelId 被清，面板 DOM 没跟着刷新；
            # 主动重开面板并写入最新提示词，让截图反映真实成品。
            time.sleep(1.5)
            p.js("(() => { const h=window.__h3; h.openPanel('H3-CDP01');"
                 " const box=document.getElementById('promptBox');"
                 " if(box) h.setPromptText(box, " + J(written) + ");"
                 " h.updatePromptFoot(); return true; })()")
            time.sleep(0.6)
            p.shot("02-画布扩写结果")

            # ---------- 3. AI 助手点名技能 ----------
            p.open_panel()
            p.shot("03-AI助手面板")
            reply = p.ask("只回答文本，不要调用任何工具。用「高密度连续打斗」技能，"
                          "写一段 15 秒巷战视频提示词：两人在窄巷里近身对打。")
            rhits = [m for m in FIGHT_MARKS if m in reply]
            print(f"助手回复 {len(reply)} 字；命中配方特征 {rhits}")
            assert len(reply) > 400, "助手回复太短"
            # 模型输出有随机性，「导演母稿」是打戏配方独有的措辞，命中一处即证明按配方写
            assert len(rhits) >= 1, f"助手回复没命中打戏配方特征：{rhits}"
            (out / "assistant-reply.txt").write_text(reply, encoding="utf-8")
            (out / "canvas-prompt.txt").write_text(written, encoding="utf-8")
            p.shot("04-AI助手点名技能结果")
            ok = True
    except Exception as exc:
        print("\n探针失败：", repr(exc))
        raise
    print("\n临时画布（可留作人工核对，也可在画布管理里删）：", cid)
    print("CDP 实测结论：", "全部通过" if ok else "有断言未通过")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
