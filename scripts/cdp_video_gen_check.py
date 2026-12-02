# -*- coding: utf-8 -*-
"""用 CDP 真浏览器验「标准生视频模式」四个入口。

场景：AI 应用文生视频 / 图生视频，画布节点文生视频 / 图生视频（H3 深链）。
用真实 catalog 与真实 UI 数据；只把 submit / tasks.get 换成假的，生成占位的
MP4 产物写到临时 assets/output。不连 ComfyUI、不写用户任务目录。

    ./.venv/Scripts/python.exe scripts/cdp_video_gen_check.py
    ./.venv/Scripts/python.exe scripts/cdp_video_gen_check.py --headed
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

MODEL = "builtin/h3-lossless"  # hardcode-ok: 探针夹具——本地 H3 文/图生视频代表
SHOTS: list[dict] = []
FAKE_TASKS: dict[str, dict] = {}


def make_outputs(outdir: Path, n: int) -> list[str]:
    """写占位 MP4；本轮验 DOM 提交链路，不验解码。"""
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "cdp-vref.png").write_bytes(
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + bytes(32))
    urls = []
    for i in range(n):
        name = f"cdp-vgen-{int(time.time())}-{i}.mp4"
        (outdir / name).write_bytes(b"\x00\x00\x00\x18ftypmp42" + bytes([i]) * 64)
        urls.append("/assets/output/" + name)
    return urls


def install_fake_executor(outputs: list[str]) -> None:
    from app import gen_api, tasks
    counter = {"n": 0}

    def fake_submit(payload: dict) -> dict:
        SHOTS.append(json.loads(json.dumps(payload, default=str)))
        counter["n"] += 1
        tid = f"cdp-vgen-task-{counter['n']}"
        FAKE_TASKS[tid] = {
            "id": tid, "task_id": tid, "status": "succeeded",
            "prompt_id": tid, "model_id": payload.get("model_id", ""),
            "created_at": time.time(), "updated_at": time.time(),
            "finished_at": time.time(), "error": "", "events": [],
            # 本地 H3 一次一条，但故意回 2 条以验多视频网格展示
            "result": {"items": [
                {"url": u, "kind": "video", "name": f"out-{i}"}
                for i, u in enumerate(outputs)
            ]},
        }
        return {"task_id": tid, "status": "queued"}

    gen_api.submit = fake_submit
    tasks.get = lambda tid: FAKE_TASKS.get(tid)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((cdp.LOOPBACK, 0))
        return int(sock.getsockname()[1])


def start_server(port: int):
    import uvicorn
    from app.main import app as application
    server = uvicorn.Server(uvicorn.Config(application, host=cdp.LOOPBACK,
                                           port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.time() + 40
    while time.time() < deadline:
        if getattr(server, "started", False):
            return server
        time.sleep(0.1)
    raise RuntimeError("服务没起来")


MODEL_SNAP = """(() => {
  const q=(s)=>document.querySelector(s), qa=(s)=>[...document.querySelectorAll(s)];
  const wrap=q('.std-gen-block[data-std-kind="video"]');
  return {
    title:(q('#modelName')||{}).textContent||'',
    ready:!!(q('#pageBody')&&!q('#pageBody').hidden),
    standard:!!wrap,
    ratioPills:qa('[data-gpill="ratio"]').map(b=>(b.textContent||'').trim()),
    tierPills:qa('[data-gpill="tier"]').map(b=>(b.textContent||'').trim()),
    durPills:qa('[data-gpill="duration"]').map(b=>(b.textContent||'').trim()),
    countPills:qa('[data-gpill="count"]').map(b=>(b.textContent||'').trim()),
    summary:(q('[data-gp-summary]')||{}).textContent||'',
    qualityRow:!!q('[data-param="quality"]:not([hidden])'),
    derivedRows:qa('[data-param="megapixels"],[data-param="aspect_ratio"]').length,
    kernelRes:(q('select[data-param="resolution"]')||{}).value||'',
    kernelDur:(q('[data-param="duration_seconds"]')||{}).value||'',
    slots:qa('.slot-up').map(z=>({accept:z.dataset.accept||'',has:z.classList.contains('has-file')})),
    videoCards:qa('.res-grid.video-grid .res-video-card').length,
    idxBadges:qa('.res-video-card .res-index').length,
    zoomBtns:qa('.res-video-card [data-zoom]').length,
    lightboxVideo:!!q('#genLightbox .gen-lb-video:not([hidden])'),
    runError:(q('#runError')||{}).textContent||''
  };
})()"""

CANVAS_SNAP = """(() => {
  const q=(s)=>document.querySelector(s), qa=(s)=>[...document.querySelectorAll(s)];
  const h=window.__h3, nodes=(h&&h.state&&h.state.nodes)||[];
  // 出片后 h3 会新建一个 output 节点，nodes 末尾不一定是生成节点；按类型找视频节点。
  const last=nodes.find(n=>n&&n.type==='minimax')||nodes[nodes.length-1]||null;
  const seg=last&&Array.isArray(last.segments)?last.segments[0]:null;
  const outs=nodes.filter(n=>n!==last&&(n.images||[]).some(m=>m&&m.kind==='video'));
  return {
    ready:!!(h&&h.state&&h.state.canvas),
    last:last?{id:String(last.id||''),type:String(last.type||''),
      model:String((last.customModel&&last.customModel.id)||''),
      aspect:String(last.aspectRatio||''),mp:last.megapixels,dur:last.duration,
      videos:(seg&&Array.isArray(seg.results)?seg.results.length:(last.videos||[]).length),
      outputVideos:outs.reduce((a,n)=>a+n.images.filter(m=>m&&m.kind==='video').length,0)}:null,
    arOpts:qa('.nd-pop-all [data-aspect]').map(b=>(b.textContent||'').trim()),
    mpOpts:qa('.nd-pop-all [data-mp]').map(b=>(b.textContent||'').trim()),
    durOpts:qa('.nd-pop-all [data-dur-preset]').map(b=>(b.textContent||'').trim()),
    ndPill:(q('.nd-main[data-act="all"]')||{}).textContent||'',
    ndRun:!!q('[data-nd="run"]'),
    runError:String((last&&last.runError)||''),
    uiSpec:!!(h&&h.uiSpec&&h.uiSpec())
  };
})()"""


def watch(page, snap_js, pred, timeout: float = 40.0, what: str = ""):
    start, seen = time.time(), None
    while time.time() - start < timeout:
        seen = page.eval(snap_js)
        if pred(seen):
            return seen
        time.sleep(0.15)
    raise AssertionError(f"等超时（{timeout:.0f}s）：{what}\n最后状态：{json.dumps(seen, ensure_ascii=False)[:600]}")


def click(page, selector: str) -> bool:
    return bool(page.eval("(()=>{const b=document.querySelector(" + json.dumps(selector) +
                          ");if(!b)return false;b.click();return true;})()"))


def pill(page, kind: str, label: str) -> bool:
    return bool(page.eval("(()=>{const bs=[...document.querySelectorAll(" +
                          json.dumps(f'[data-gpill="{kind}"]') + ")];"
                          "const b=bs.find(x=>(x.textContent||'').trim()===" + json.dumps(label) +
                          ");if(!b)return false;b.click();return true;})()"))


def shot(page, outdir: Path, name: str) -> None:
    path = page.shot(str(outdir / name))
    print(f"    📷 {path}", flush=True)


def check_app(page, base: str, outdir: Path, i2v: bool) -> None:
    tag = "图生视频" if i2v else "文生视频"
    print(f"  AI 应用 · {tag}（比例 / 分辨率 / 时长 → 多视频网格）", flush=True)
    page.goto(f"{base}/model-app?id={MODEL}")
    page.wait_for("!!(document.querySelector('#pageBody') && !document.querySelector('#pageBody').hidden)",
                  what=f"{tag}模型页没加载")
    s = watch(page, MODEL_SNAP, lambda x: x["standard"], what="标准生视频胶囊没渲染")
    assert s["ratioPills"] and s["tierPills"] and s["durPills"], f"胶囊不齐：{s}"
    assert not s["qualityRow"] and not s["derivedRows"], f"画质或派生尺寸没收口：{s}"
    assert not s["countPills"], f"H3 不支持批处理，不该摆数量胶囊：{s}"
    print(f"    ✓ 胶囊：比例{s['ratioPills']} 分辨率{s['tierPills']} 时长{s['durPills']}（无画质/数量）", flush=True)

    ratio = next((x for x in s["ratioPills"] if "16:9" in x), s["ratioPills"][0])
    assert pill(page, "ratio", ratio), f"点不到比例 {ratio}"
    time.sleep(0.2)
    tiers = page.eval(MODEL_SNAP)["tierPills"]
    tier = next((x for x in tiers if "720p" in x), tiers[-1])
    assert pill(page, "tier", tier), f"点不到分辨率 {tier}"
    assert pill(page, "duration", "10s"), "点不到 10s"
    time.sleep(0.25)
    s2 = page.eval(MODEL_SNAP)
    assert "10s" in s2["summary"] and tier in s2["summary"], f"汇总没跟上：{s2['summary']}"
    assert s2["kernelRes"] and s2["kernelDur"] == "10", f"内核没写回：{s2}"
    print(f"    ✓ 汇总：{s2['summary']}；内核 resolution={s2['kernelRes']} duration=10", flush=True)
    shot(page, outdir, f"app-vgen-{'i2v' if i2v else 't2v'}-pills.png")

    if i2v:
        src = outdir / "cdp-vref.png"
        src.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(64))
        ok = page.eval("""(() => {
          const zone=document.querySelector('.slot-up[data-accept="images"]');
          const input=zone&&zone.parentNode.querySelector('input[type=file]');
          if(!input) return 'no-input';
          const dt=new DataTransfer();
          dt.items.add(new File([new Uint8Array([137,80,78,71,13,10,26,10])],
            'cdp-vref.png',{type:'image/png'}));
          input.files=dt.files; input.dispatchEvent(new Event('change',{bubbles:true}));
          return 'ok';
        })()""")
        assert ok == "ok", f"塞参考图失败：{ok}"
        watch(page, MODEL_SNAP, lambda x: any(z["has"] for z in x["slots"]), what="参考图没上传")

    page.eval("document.querySelector('#promptInput').value='无人机掠过青瓦白墙，晨雾'")
    before = len(SHOTS)
    assert click(page, "#runBtn"), "点不到立即运行"
    watch(page, MODEL_SNAP, lambda x: x["videoCards"] >= 2, what="多视频网格没出现")
    payload = next((p for p in SHOTS[before:] if isinstance(p, dict) and p.get("model_id")), None)
    assert payload, f"没抓到 payload：{SHOTS[before:]}"
    p = payload.get("params") or {}
    assert p.get("resolution") and str(p.get("duration_seconds")) == "10", f"标准字段不对：{p}"
    assert "quality" not in p, "画质不该进 payload"
    if i2v:
        assert (payload.get("refs") or {}).get("images"), f"图生视频 refs.images 缺失：{payload}"
    s3 = page.eval(MODEL_SNAP)
    assert s3["idxBadges"] >= 2 and s3["zoomBtns"] >= 2, f"多视频角标/放大缺失：{s3}"
    if click(page, ".res-video-card [data-zoom]"):
        time.sleep(0.2)
        assert page.eval(MODEL_SNAP)["lightboxVideo"], "视频灯箱没打开"
        page.eval("(()=>{const b=document.getElementById('genLightbox');if(b)b.hidden=true;})()")
    print(f"    ✓ payload: resolution={p['resolution']} duration_seconds=10（无 quality）"
          + ("；refs.images 已带图" if i2v else ""), flush=True)
    print(f"    ✓ 结果网格 {s3['videoCards']} 条 / 序号 {s3['idxBadges']} / 放大 {s3['zoomBtns']}", flush=True)
    shot(page, outdir, f"app-vgen-{'i2v' if i2v else 't2v'}-result.png")


def open_canvas(page, base: str) -> str:
    page.goto(f"{base}/h3")
    page.wait_for("!!document.querySelector('#board')", what="画布页没打开")
    cid = page.eval(
        "fetch('/api/canvases',{method:'POST',headers:{'Content-Type':'application/json'},"
        "body:JSON.stringify({title:'CDP 生视频探针',kind:'h3'})})"
        ".then(r=>r.json()).then(d=>(d.canvas&&d.canvas.id)||'')")
    assert cid, "建画布失败"
    page.goto(f"{base}/h3/{cid}?model={MODEL}")
    page.wait_for("!!(window.__h3&&window.__h3.state&&window.__h3.state.canvas"
                  "&&window.__h3.state.nodes.length>=1)", timeout=45, what="深链没建出节点")
    page.eval("(()=>{const p=document.getElementById('panel');if(p)p.hidden=true;"
              "const nd=window.__nd;if(nd&&nd.syncHost)nd.syncHost();})()")
    page.wait_for("!!document.querySelector('.nd-main[data-act=\"all\"]')",
                  timeout=25, what="dock 汇总 pill 没出现")
    time.sleep(0.3)
    return cid


def check_canvas(page, base: str, outdir: Path, i2v: bool) -> None:
    tag = "图生视频" if i2v else "文生视频"
    print(f"  画布节点 · {tag}（dock 标准档 → 提交 → 结果落节点）", flush=True)
    open_canvas(page, base)
    ok = page.eval("(()=>{const b=document.querySelector('.nd-main[data-act=\"all\"]');"
                   "if(!b)return false;b.click();return true;})()")
    assert ok, "点不到 dock 参数 pill"
    page.wait_for("!!document.querySelector('.nd-pop-all [data-mp]')", what="dock 参数卡没渲染")
    s = page.eval(CANVAS_SNAP)
    assert s["arOpts"] and s["mpOpts"] and s["durOpts"], f"dock 档位不齐：{s}"
    assert any("720p" in x for x in s["mpOpts"]), f"MP 档没标标准档名：{s['mpOpts']}"
    print(f"    ✓ dock：比例{s['arOpts']} 分辨率{s['mpOpts']} 时长{s['durOpts']}", flush=True)

    dur = "10s" if "10s" in s["durOpts"] else s["durOpts"][-1]
    page.eval("(()=>{const b=[...document.querySelectorAll('.nd-pop-all [data-dur-preset]')]"
              ".find(x=>(x.textContent||'').trim()===" + json.dumps(dur) + ");if(b)b.click();})()")
    time.sleep(0.2)
    s2 = page.eval(CANVAS_SNAP)
    assert str(s2["last"]["dur"]) == dur.replace("s", ""), f"时长没写回节点：{s2['last']}"
    print(f"    ✓ 时长胶囊点选后节点 duration={s2['last']['dur']}", flush=True)
    shot(page, outdir, f"canvas-vgen-{'i2v' if i2v else 't2v'}-pills.png")

    page.eval("(()=>{const h=window.__h3;const n=h.state.nodes[h.state.nodes.length-1];"
              "h.setPromptOf(n,'无人机掠过青瓦白墙，晨雾');h.render&&h.render();})()")
    if i2v:
        # H3 的参考图走上游连线（upstreamMedia），不是节点自己的 images；
        # 造一张素材卡并连到视频节点，才是用户真实操作路径。
        page.eval("(()=>{const h=window.__h3,s=h.state,n=s.nodes[s.nodes.length-1];"
                  "const img={id:'CDP-I2V-REF',type:'image',x:(n.x||0)-220,y:n.y||0,"
                  "images:[{url:'/assets/output/cdp-vref.png',kind:'image',name:'参考图'}]};"
                  "if(!s.nodes.some(x=>x.id===img.id))s.nodes.push(img);"
                  "if(!s.connections.some(c=>c.from===img.id&&c.to===n.id))"
                  "s.connections.push({id:'CDP-I2V-CONN',from:img.id,to:n.id});"
                  "h.render&&h.render();})()")
    time.sleep(0.25)
    before = len(SHOTS)
    assert click(page, '[data-nd="run"]'), "点不到 dock 生成按钮"
    time.sleep(2)
    dbg = page.eval(CANVAS_SNAP)
    print(f"    · 调试：shots={len(SHOTS)-before} runError={dbg['runError']!r}", flush=True)
    watch(page, CANVAS_SNAP, lambda x: x["last"] and x["last"]["videos"] >= 1,
          timeout=50, what="视频结果没落节点")
    payload = next((p for p in SHOTS[before:] if isinstance(p, dict) and p.get("model_id")), None)
    assert payload, f"画布没抓到 payload：{SHOTS[before:]}"
    p = payload.get("params") or {}
    assert str(p.get("duration_seconds")) == dur.replace("s", ""), f"画布时长没进 payload：{p}"
    # 画布走旧契约（inline params）：标准档已展开成 aspect_ratio + megapixels；
    # 应用页走新契约 resolution=WxH。两条链路都为标准档服务，别强求字段同名。
    size_desc = p.get("resolution") or f"{p.get('aspect_ratio')} / {p.get('megapixels')}MP"
    assert p.get("resolution") or (p.get("aspect_ratio") and p.get("megapixels")), (
        f"画布尺寸字段不对：{p}")
    if i2v:
        assert (payload.get("refs") or {}).get("images"), f"画布图生视频 refs.images 缺失：{payload}"
    print(f"    ✓ 画布 payload: 尺寸={size_desc} duration_seconds={p.get('duration_seconds')}", flush=True)
    shot(page, outdir, f"canvas-vgen-{'i2v' if i2v else 't2v'}-result.png")


def run(headed: bool, outdir: Path) -> int:
    outputs = make_outputs(outdir / "output", 2)
    from app import config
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
            check_app(page, base, outdir, i2v=False)
            check_app(page, base, outdir, i2v=True)
            check_canvas(page, base, outdir, i2v=False)
            check_canvas(page, base, outdir, i2v=True)
            errs = [e for e in browser.console_errors if "favicon" not in e.lower()]
            if errs:
                print(f"  ⚠ 控制台报错 {len(errs)} 条（前 3）：{errs[:3]}", flush=True)
            print("\n  ✅ 四个视频场景全部通过", flush=True)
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
    ap = argparse.ArgumentParser(description="CDP 标准生视频四入口真机验证")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    outdir = Path(args.out) if args.out else Path(tempfile.mkdtemp(prefix="cdp-vgen-"))
    outdir.mkdir(parents=True, exist_ok=True)
    print(f"证据目录：{outdir}\n", flush=True)
    raise SystemExit(run(args.headed, outdir))
