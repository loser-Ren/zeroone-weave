# -*- coding: utf-8 -*-
"""剧本 → 设定提取 → 四视图 / 场景 / 道具 → 分镜 → 首帧 → 成片。

和 `cdp_script_flow.py` 的分工
------------------------------
那份脚本验的是「链路通不通」（4 个镜头、1 个视频，够断言就行）。这一份跑的是
**一条真实的内容生产线**：先把剧本拆成可复用的设定资产（角色四视图、场景图、
道具图），再用设定图锁住分镜，最后出片。设定资产是分镜一致性的来源——没有它们，
每一镜的脸和衣服都会各长各的。

三个决定，都是有代价的选择
--------------------------
1. **四视图/场景/道具的提示词在脚本里写死，不交给模型自由发挥。**
   四格排版是硬约束（同一角色、同一水平线、无分隔线），模型改一个字就可能排成
   一张合影。剧本里的外观描述逐字搬进模板，可复现也便于 review。
2. **分镜提示词交给 AI 助手。** 这是它真正擅长的事——读时间轴、按镜头语言组织
   画面、把锁定外观逐镜复用。但**一次只让它写两镜**：上一版一次四镜 3600 字，
   撞上 max_tokens 截断，四个节点写进半截提示词，出图全是残句。
3. **提交与等待分开。** 视频一条两分钟起，`node.generate_many` 带 wait 会把一条
   CDP 求值挂十几分钟；这里只提交，然后轮询画布 JSON 判产物——断线重连也不丢。

用法：
    ./.venv/Scripts/python.exe scripts/cdp_story_pipeline.py --script <剧本.docx>
    ./.venv/Scripts/python.exe scripts/cdp_story_pipeline.py --canvas <id> --from-phase 3
阶段：1 提取设定 · 2 建四视图/场景/道具节点 · 3 生设定图 · 4 写分镜
      5 生首帧 · 6 生成视频 · 7 入资产库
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
from cdp_script_flow import Flow, build_canvas, video_urls  # noqa: E402

DEFAULT_BASE = "http://127.0.0.1:3302"

# ------------------------------------------------------------------ 设定提示词
# 四视图模板来自 app/asset_templates.py（正面胸像 / 正面全身 / 正侧 / 背面），
# 人物描述逐字取自剧本【角色锁定】——两个字都不改，改了就跟着改分镜。
_FOUR_VIEW = (
    "一张角色四视图设定图，单一画面从左到右并排四格："
    "第一格正面胸像，第二格正面全身站姿，第三格正侧面全身站姿，第四格背面全身站姿。"
    "四格中的人物必须是同一个角色：五官、发型、发色、体型、服装、配饰、配色完全一致，"
    "取景高度与人物比例统一，站在同一水平线上。\n"
    "人物设定：{who}\n"
    "风格：写实级 3D CG 电影角色设定，PBR 物理材质，皮肤次表面散射，布料与毛发物理模拟，"
    "精致建模，2K 超清细节，电影级布光\n"
    "画面规格：横版四格排版，中性影棚灰背景，均匀柔光、无投影、无分隔线、无白边，"
    "角色设定图 / 定妆照风格，写实细节，全身格从头顶到鞋底完整入画。\n"
    "禁止：多个不同角色、四格之间五官或服装漂移、分格边框、彩色或杂乱背景、字幕文字、水印、"
    "畸形手指、多余肢体、二次元 / 卡通 / 三渲二风格、真人实拍。"
)

_NV = (
    "女剑修，成年东方女性，冷艳高贵气质，眼神锐利；银白长发及腰，红色花饰头饰＋金色流苏链坠垂落，"
    "额间红色菱形印记；红白渐变长裙（上身金色刺绣纹样＋腰部红色丝绸层叠＋下摆半透明白色薄纱），赤足；"
    "手持月华长剑（银白剑身＋金色纹路＋金色剑格＋红色剑穗）"
)
_NAN = (
    "男剑客，成年东方男性，冷峻坚毅，眼神如鹰；黑色长发高马尾（凌乱发丝散落），左脸颊暗金能量粒子痕迹；"
    "黑色战损破旧长袍（多层布条＋皮革护臂＋深色腰带＋破旧战靴）；背后斜挎双剑（一长一短，暗金色剑身＋黑色缠绕柄）"
)

_SCENE = (
    "场景设定图：浮空仙山宗门·中央圆形石质平台。直径约三十米的青石平台，地面刻有古老能量纹路；"
    "平台边缘是汉白玉石栏杆，栏杆外翻涌云海；平台左侧一棵盛开的樱花树，花瓣随风飘落；"
    "远处层叠浮空仙岛与飞檐翘角古建筑群，瀑布从浮空岛边缘倾泻落入云海；"
    "天空悬浮巨大蓝色环形法阵，能量纹路流转，光柱冲天。\n"
    "光型：高空午后侧逆光，法阵蓝光作环境补光，云海反光托住暗部，高对比、体积光。\n"
    "空气与前景：平台边缘云海翻涌的湿雾、空气透视层次、近景樱花枝作前景遮挡。\n"
    "画面规格：16:9 电影场景概念图，写实级 3D CG，PBR 材质，2K 超清，蓝白金主色调，"
    "空场无人物、无文字、无 LOGO、无 UI。"
)

_PROP_SWORD = (
    "道具设定图，单一物件：月华长剑。全长约一米二，剑身为银白月华质感，剑脊有金色纹路流转，"
    "剑格金色，剑柄缠绕红绳，剑首垂红色剑穗，剑身隐约透出冰蓝内芯光。\n"
    "画面规格：正方形，物件居中 45 度侧视展示，纯中性浅灰背景，柔和棚拍光，材质细节清晰，"
    "无人物、无手、无文字、无水印。"
)

_PROP_TWIN = (
    "道具设定图，单一画面并排展示两把武器：男剑客的双剑（一长一短）。暗金色剑身，"
    "表面蚀刻暗金能量纹路，剑柄黑色麻绳缠绕，护手与剑鞘为黑色皮革包铁，战损磨损质感。\n"
    "画面规格：正方形，两把武器平行横放、尺寸比例真实，纯中性浅灰背景，柔和棚拍光，"
    "无人物、无手、无文字、无水印。"
)

# 名称即主键：phase 3/5/6 靠名字回查节点，进程重启也能续跑
SETUPS = [
    {"name": "设定 · 女剑修四视图", "text": _FOUR_VIEW.format(who=_NV),
     "aspect": "16:9", "long": 1536, "pos": (0, 0)},
    {"name": "设定 · 男剑客四视图", "text": _FOUR_VIEW.format(who=_NAN),
     "aspect": "16:9", "long": 1536, "pos": (620, 0)},
    {"name": "设定 · 浮空仙山场景", "text": _SCENE,
     "aspect": "16:9", "long": 1536, "pos": (1240, 0)},
    {"name": "设定 · 月华长剑", "text": _PROP_SWORD,
     "aspect": "1:1", "long": 1024, "pos": (1860, 0)},
    {"name": "设定 · 暗金双剑", "text": _PROP_TWIN,
     "aspect": "1:1", "long": 1024, "pos": (2220, 0)},
]

SHOT_NAMES = ["镜头1 · 0-2秒", "镜头2 · 2-5秒", "镜头3 · 5-8秒", "镜头4 · 8-10秒"]
SHOT_SECONDS = [2, 3, 3, 2]
SHOT_POS = [(0, 760), (470, 760), (940, 760), (1410, 760)]

# _NV/_NAN 以角色名开头（供四视图模板直接用），LOCK 里已带「角色名：」前缀，
# 去掉开头避免「女剑修：女剑修，…」这种复读
_NV_BODY = _NV.split("，", 1)[1]
_NAN_BODY = _NAN.split("，", 1)[1]

LOCK = (
    "【锁定】写实级 3D CG 电影级渲染，PBR 物理渲染，全局光照，体积光，电影级布光，HDR，"
    "高对比度，景深虚化，胶片颗粒，35mm 胶片摄影；人物精致建模、皮肤次表面散射、布料与毛发物理；"
    "华丽玄幻 CG 特效，剑气、冲击波、碎石飞溅、烟尘弥漫；16:9。\n"
    "场景：浮空仙山宗门·中央圆形青石平台，地面刻古老能量纹路，边缘汉白玉栏杆，栏外翻涌云海；"
    "平台左侧盛开樱花树，远处层叠浮空仙岛与飞檐翘角古建筑，瀑布倾泻入云海；"
    "天空悬浮巨大蓝色环形法阵。主色调蓝白金；女剑修能量＝金红＋银白，男剑客能量＝暗金＋墨黑，碰撞＝紫金。\n"
    f"女剑修：{_NV_BODY}；无伤势，服装完整。\n"
    f"男剑客：{_NAN_BODY}；无伤势，服装完整。\n"
    "画面中只有这两人，禁止第三人、禁止字幕文字 LOGO、禁止 2D / 卡通 / 三渲二。"
)


# ------------------------------------------------------------------ 小工具


def J(value) -> str:
    return json.dumps(value, ensure_ascii=False)


class Pipe:
    def __init__(self, flow: Flow, out: Path):
        self.f = flow
        self.out = out

    # ---------------------------------------------------------- 画布

    def tool(self, name: str, args: dict, timeout: float = 60.0):
        """跑一个画布工具。执行的仍是页面里的 __cagent——和助手走同一条路。"""
        expr = (f"window.__cagent.runTool({J(name)}, {J(args)})")
        return self.f.js(expr, timeout=timeout)

    def node_by_name(self, name: str, kind: str = "") -> dict:
        for n in self.f.nodes():
            if str(n.get("name") or n.get("title") or "") == name:
                if not kind or n.get("type") == kind:
                    return n
        return {}

    def make_image_node(self, name: str, text: str, pos, aspect: str, long: int) -> str:
        got = self.tool("node.create", {"node_type": "image", "name": name,
                                        "text": text, "x": pos[0], "y": pos[1]})
        nid = str((got or {}).get("node_id") or "")
        if not nid:
            raise RuntimeError(f"建节点失败：{name} → {got}")
        self.tool("node.set_params", {"node_ids": [nid],
                                      "params": {"model": "qwen21-turbo-t2i",
                                                 "aspectRatio": aspect, "imgLong": long,
                                                 "imgCount": 1}})
        return nid

    def submit(self, ids: list[str]):
        """只提交，不等：视频几分钟一条，带着等会挂死一条求值连接。"""
        return self.tool("node.generate_many", {"node_ids": ids, "wait": 0}, timeout=120)

    def wait_images(self, ids: list[str], timeout: float = 900) -> dict:
        t0 = time.time()
        got: dict[str, str] = {}
        while time.time() - t0 < timeout:
            nodes = {n.get("id"): n for n in self.f.nodes()}
            for nid in ids:
                n = nodes.get(nid) or {}
                url = str(n.get("finalUrl") or "")
                imgs = n.get("images") or []
                if not url and imgs:
                    url = str((imgs[0] or {}).get("url") or "")
                if url.endswith((".png", ".jpg", ".jpeg", ".webp")):
                    got[nid] = url
            if len(got) == len(ids):
                return got
            time.sleep(5)
        return got

    def wait_videos(self, ids: list[str], timeout: float = 1800) -> dict:
        t0 = time.time()
        got: dict[str, list[str]] = {}
        while time.time() - t0 < timeout:
            nodes = {n.get("id"): n for n in self.f.nodes()}
            for nid in ids:
                urls = video_urls(nodes.get(nid) or {})
                if urls:
                    got[nid] = urls
            print(f"    出片 {len(got)}/{len(ids)}（{time.time() - t0:.0f}s）")
            if len(got) == len(ids):
                return got
            time.sleep(15)
        return got


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=DEFAULT_BASE)
    ap.add_argument("--script", default="")
    ap.add_argument("--canvas", default="")
    ap.add_argument("--model", default="")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--out", default="")
    ap.add_argument("--from-phase", type=int, default=1)
    args = ap.parse_args()

    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = Path(args.out or (ROOT / "logs" / f"story-pipeline-{stamp}"))
    out.mkdir(parents=True, exist_ok=True)

    canvas_id = args.canvas or build_canvas(args.base, "剧本 → 四视图 → 分镜 → 成片")
    print(f"画布 {canvas_id}  产物 {out}")

    with cdp.Browser.launch(headless=not args.headed) as browser:
        page = browser.new_page()
        flow = Flow(args.base, page, out)
        flow.canvas_id = canvas_id
        pipe = Pipe(flow, out)
        page.goto(f"{args.base}/h3/{canvas_id}", timeout=60)
        page.wait_for("window.__cagent && window.__cagent.canvasState &&"
                      " !!window.__cagent.canvasState().canvas", 60, what="画布载入")
        flow.open_panel()
        flow.pick_model(args.model)
        flow.shot("00-空画布")

        # ------------------------------------------------ 1 提取设定
        if args.from_phase <= 1:
            if args.script:
                flow.attach(Path(args.script))
            flow.ask(
                "读这份剧本，把拍片需要的设定一次性整理出来，只输出结构化内容，不要在画布上建节点。\n"
                "1) 人物表：每个角色的身份、外观（发型/服饰/配饰/武器）、气质、能量色，一个字段都不能漏；\n"
                "2) 人物关系：两人是什么关系、为什么打、力量对比与各自的战斗风格；\n"
                "3) 场景：空间结构、光型（光源从哪来）、空气与前景（雾/尘/花瓣）、主色调；\n"
                "4) 道具：逐件列出武器与关键物件，写清材质、纹路、尺寸、磨损程度；\n"
                "5) 最后附一段【锁定】：把画风基准＋场景＋两个角色的外观压成一段，供后面每个镜头复用。",
                wait_s=240, label="阶段1 提取设定")
            flow.wait_saved()
            flow.shot("01-设定提取")
            reply = flow.js("(() => { const l=document.querySelectorAll('#gaMsgs > *');"
                            " return l.length ? l[l.length-1].innerText : ''; })()")
            with (out / "settings.md").open("w", encoding="utf-8") as fh:
                fh.write(str(reply or ""))
            hits = [w for w in ("女剑修", "男剑客", "道具", "场景") if w in str(reply or "")]
            flow.check(len(hits) >= 3, "设定表覆盖人物/场景/道具", f"命中 {hits}")

        # ------------------------------------------------ 2 建设定节点
        if args.from_phase <= 2:
            made = []
            for s in SETUPS:
                nid = pipe.make_image_node(s["name"], s["text"], s["pos"], s["aspect"], s["long"])
                made.append({"name": s["name"], "id": nid})
                print(f"  · {s['name']} → {nid}")
            (out / "setup-nodes.json").write_text(
                json.dumps(made, ensure_ascii=False, indent=2), encoding="utf-8")
            flow.wait_saved()
            flow.fit_view()
            flow.shot("02-设定节点")
            flow.check(len(made) == len(SETUPS), "设定节点全部建出", f"{len(made)} 个")

        # ------------------------------------------------ 3 生设定图
        if args.from_phase <= 3:
            ids = [pipe.node_by_name(s["name"]).get("id") for s in SETUPS]
            ids = [i for i in ids if i]
            flow.check(len(ids) == len(SETUPS), "按名字回查到全部设定节点", f"{len(ids)}")
            print("  提交设定图生成：", ids)
            pipe.submit(ids)
            got = pipe.wait_images(ids, timeout=1200)
            flow.check(len(got) >= 4, "设定图基本出齐", f"{len(got)}/{len(ids)}")
            for name, url in got.items():
                print(f"    {name} → {url}")
            flow.wait_saved()
            flow.fit_view()
            flow.shot("03-设定图")

        # ------------------------------------------------ 4 写分镜
        if args.from_phase <= 4:
            shots = []
            for i, name in enumerate(SHOT_NAMES):
                n = pipe.node_by_name(name, "image")
                if not n:
                    nid = pipe.make_image_node(name, "（待写）", SHOT_POS[i], "16:9", 1024)
                    shots.append({"name": name, "id": nid})
                else:
                    shots.append({"name": name, "id": n.get("id")})
            print("  分镜节点：", shots)
            for rnd in (0, 1):
                pair = shots[rnd * 2: rnd * 2 + 2]
                lines = "\n".join(
                    f"{s['name']}（{SHOT_SECONDS[rnd * 2 + k]} 秒）：节点 id = {s['id']}"
                    for k, s in enumerate(pair))
                flow.ask(
                    "接着写分镜提示词。这一轮只处理两个镜头，用 prompt.set 写进对应节点，不要生成。\n"
                    f"{LOCK}\n\n{lines}\n\n"
                    "每条 700-900 字，按这个结构写：\n"
                    "① 镜头语言：焦段、光圈、机位、运镜（照剧本括号里的镜头提示写，不要另编）；\n"
                    "② 画面主体：谁在哪、做什么，动作要具体到身体朝向与武器姿态；\n"
                    "③ 特效与光影：剑气/能量色/粒子/火花/环境破坏，以及光从哪来；\n"
                    "④ 收尾：16:9，只有这两人，无字幕无 LOGO。\n"
                    "外观、服装、武器必须和【锁定】逐字一致。写完报每条字数。",
                    wait_s=420, label=f"阶段4 分镜提示词 {rnd + 1}/2")
                flow.wait_saved()

            nodes = [pipe.node_by_name(s["name"], "image") for s in shots]
            empty = [n.get("name") for n in nodes
                     if len(str(n.get("prompt") or n.get("text") or "")) < 300]
            flow.check(not empty, "四镜都写进了成段提示词", f"过短/空：{empty}")
            joined = "\n".join(str(n.get("prompt") or n.get("text") or "") for n in nodes)
            hits = [w for w in ("女剑修", "男剑客", "浮空", "云海", "樱花", "飞檐") if w in joined]
            print("  · 剧本专名命中：", hits, "｜总字数", len(joined))
            flow.check(len(hits) >= 4, "分镜沿用剧本设定", f"命中 {hits}")
            flow.fit_view()
            flow.shot("04-分镜提示词")

        # ------------------------------------------------ 5 生首帧
        if args.from_phase <= 5:
            refs = [pipe.node_by_name(n).get("id")
                    for n in ("设定 · 女剑修四视图", "设定 · 男剑客四视图", "设定 · 浮空仙山场景")]
            refs = [r for r in refs if r]
            shot_ids = [pipe.node_by_name(n, "image").get("id") for n in SHOT_NAMES]
            shot_ids = [s for s in shot_ids if s]
            for sid in shot_ids:
                for ref in refs:
                    try:
                        pipe.tool("node.connect", {"from": ref, "to": sid})
                    except Exception as exc:      # 已连过就跳过
                        print(f"   连线跳过 {ref}→{sid}：{exc}")
            flow.check(bool(refs), "参考图节点可用", f"{len(refs)} 张")
            print("  提交首帧：", shot_ids)
            pipe.submit(shot_ids)
            got = pipe.wait_images(shot_ids, timeout=1200)
            flow.check(len(got) >= 3, "分镜首帧基本出齐", f"{len(got)}/{len(shot_ids)}")
            for sid, url in got.items():
                print(f"    {sid} → {url}")
            flow.wait_saved()
            flow.fit_view()
            flow.shot("05-分镜首帧")

        # ------------------------------------------------ 6 生成视频
        if args.from_phase <= 6:
            shots = []
            for i, name in enumerate(SHOT_NAMES):
                n = pipe.node_by_name(name, "image")
                if n:
                    shots.append({"name": name,
                                  "prompt": str(n.get("prompt") or n.get("text") or "")})
            flow.check(len(shots) == len(SHOT_NAMES), "四镜提示词齐了", f"{len(shots)} 条")
            got = pipe.tool("flow.batch", {
                "shots": [{"name": s["name"], "prompt": s["prompt"],
                           "duration": SHOT_SECONDS[i], "aspectRatio": "16:9"}
                          for i, s in enumerate(shots)],
                "stages": ["video"], "auto_run": False, "x": 0, "y": 1320,
            }, timeout=120)
            # flow.batch 的 made 是「已出片条数」，节点清单在 shots 里（这两个名字
            # 太像，第一版就栽在这儿：拿到 0 当成没建出节点）
            rows = (got or {}).get("shots") or []
            flow.check(len(rows) == len(SHOT_NAMES), "视频节点建出", f"{len(rows)} 个")
            print("  视频节点：", [(r.get("name"), r.get("video_id")) for r in rows])
            # 首帧连到视频节点：h3 的第一条上游图就是首帧
            for row in rows:
                src = pipe.node_by_name(str(row.get("name") or ""), "image")
                if src:
                    try:
                        pipe.tool("node.connect",
                                  {"from": src.get("id"), "to": row.get("video_id")})
                    except Exception as exc:
                        print(f"   首帧连线跳过：{exc}")
            flow.wait_saved()
            flow.fit_view()
            flow.shot("06-视频节点")

            vids = [str(r.get("video_id")) for r in rows]
            print("  提交视频：", vids)
            pipe.submit(vids)
            done = pipe.wait_videos(vids, timeout=2400)
            flow.check(len(done) >= 2, "至少两镜出片", f"{len(done)}/{len(vids)}")
            for nid, urls in done.items():
                print(f"    {nid} → {urls[0]}")
            flow.wait_saved()
            flow.fit_view()
            flow.shot("07-成片")

        # ------------------------------------------------ 7 入资产库
        if args.from_phase <= 7:
            all_ids = [pipe.node_by_name(s["name"]).get("id") for s in SETUPS]
            all_ids += [pipe.node_by_name(n, "image").get("id") for n in SHOT_NAMES]
            vids = [n.get("id") for n in flow.nodes() if str(n.get("type")) == "minimax"]
            ids = [i for i in all_ids + vids if i]
            res = pipe.tool("assets.save", {"node_ids": ids,
                                            "tags": ["剧本设定", "四视图", "分镜"]},
                            timeout=180)
            saved = (res or {}).get("saved") or []
            print(f"  入资产库 {len(saved)} 条")
            flow.shot("08-资产入袋")

        flow.http.close()

    print("\n完成。产物目录：", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
