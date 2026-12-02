"""内置工作流全参数审计：静态矩阵 + 实跑取样 + HTML 报告。

三个阶段可分开跑（静态很快、实跑吃显存）：

    python scripts/builtin_audit.py --phase static
    python scripts/builtin_audit.py --phase live --only image
    python scripts/builtin_audit.py --phase report

产物全部落在 data/tmp/builtin_audit/：
    static.json   每条用例的入参、落点、断言结果
    live.json     实跑任务、耗时、产物路径
    media/        产物缩略图（报告内嵌用）
    report.html   报告本体

设计原则：
- 一律走真实链路（HTTP /api/canvas/resources/compose 与 /api/gen/tasks），
  不直接调内部函数，避免「测的和跑的不是同一条路」。
- 断言只看契约声明与模板落点，不猜；对不上就记 FAIL 并留原文。
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "tmp" / "builtin_audit"
MEDIA = OUT / "media"
APP = os.environ.get("AUDIT_APP", "http://127.0.0.1:3200")

BUILTIN_PREFIX = "builtin/"


# ---------------------------------------------------------------- HTTP 工具


def _req(method: str, path: str, payload: dict | None = None, timeout: int = 120):
    url = APP + path
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {"raw": raw[:800]}
    except Exception as exc:  # 连接失败等
        return 0, {"error": f"{type(exc).__name__}: {exc}"}


def compose(class_id: str, tool: str, values: dict, refs: dict | None = None):
    body = {"class": class_id, "tool": tool, "values": values}
    if refs:
        body["refs"] = refs
    return _req("POST", "/api/canvas/resources/compose", body)


# ---------------------------------------------------------------- 用例定义

# 参考素材：三张不同内容的图，便于分辨「第几张被用了」
REF_IMAGES = [
    "assets/input/adopt_20261116_075742_1.jpg",  # 白衣束发少年（3D 卡通）
    "assets/input/A_tuanzi_fullbody_1080p_1794154188_8de75d.png",  # 黄衣双丸子头女孩
    "assets/input/Krea2-2ST-20260914083854_00001__1794523324_7c80d6.png",
    "assets/input/Q3_q_kittens_play_1920x1080_1794155778_081bc6.png",
    "assets/input/Q3_q_kittens_play_1920x1080_1794177155_2abb28.png",
    "assets/input/Snipaste_2026-09-12_08-09-44_1794188529_8f1fe4.png",
    "assets/input/Snipaste_2026-09-12_08-10-30_1794494981_d05f16.png",
    "assets/input/adopt_20261116_080619_1.jpg",
    "assets/input/adopt_20261116_080830_1.jpg",
]

PROMPTS = {
    "builtin/h3-lossless": "一个镜头：穿白衣的束发少年站在米色背景前，缓慢转头看向镜头，发丝随动作轻晃，柔和的顶光。",
    "builtin/h3-anchor": "接上一个镜头：同一少年向前走两步，停下，视线落在画面右侧，背景保持米色。",
    "builtin/h3-lipsync": "少年微微张口说话，眼神平视镜头，说完轻轻抿唇，其余保持不动。",
    "builtin/h3-lipsync-anchor": "少年继续说话，语气平稳，说完低头看向手中，身体轻微前倾。",
    "builtin/h3-full-single": "一个固定机位：白衣少年静立在米色背景前，只有衣角被微风带动，光线从左上斜射。",
    "builtin/qwen21-turbo-t2i": "一只橘猫坐在木窗台上，午后斜光，背景是虚化的绿植，胶片质感，细节清晰。",
    "builtin/moss-t2i": "一位穿灰色工装的中年男人靠在砖墙上抽烟，侧脸被斜射的阳光切开，皮肤有毛孔与汗迹，背景是褪色红砖与旧自行车，浅景深，胶片颗粒。",
    "builtin/qwen21-turbo-edit": "在<image1>中，把人物的服装换成<image2>中的样式，面部特征、发型与姿态保持不变，光线与原图一致。",
    "builtin/qwen21-turbo-inpaint": "把选中区域里的物体换成一只青苹果，保持原图的暖色光影与桌面反光。",
    "builtin/qwen21-turbo-remove": "移除透明区域中的物体，无缝延展为米色背景，保留原有光影方向。",
    "builtin/qwen21-turbo-outpaint": "把画面自然向外延展，保持人物的服装与米色背景一致。",
    "builtin/upscale-esrgan": "",
    "builtin/upscale-vosr2-seedvr2": "",
}


def load_models() -> dict:
    """从目录接口取内置条目（含 params / request / kind）。"""
    status, body = _req("GET", "/api/gen/models?include_hidden=1")
    if status != 200:
        raise SystemExit(f"目录接口不可用：{status} {body}")
    rows = body.get("models") if isinstance(body, dict) else body
    return {m["id"]: m for m in rows if str(m.get("id", "")).startswith(BUILTIN_PREFIX)}


def param_default(model: dict, name: str):
    spec = (model.get("params") or {}).get(name) or {}
    if "default" in spec and spec["default"] not in (None, ""):
        return spec["default"]
    if spec.get("type") == "select":
        opts = spec.get("options") or []
        return (opts[0] or {}).get("value") if opts and isinstance(opts[0], dict) else (opts[0] if opts else None)
    if spec.get("min") is not None:
        return spec["min"]
    return None


# 目录暴露名 → 画布组装名。H3 引擎走 `duration_seconds`，画布 resource_spec 走 `duration`：
# 两条链路各自一致，但外部脚本按目录名递值会踩空（compose 会报缺 duration）。
VALUE_ALIASES = {"duration_seconds": "duration"}
# 这几个是 resolution 展开后的落点：同时递「档位 + 派生值」时后者优先，
# 会让档位静默失效（实测 7 档全出 1024×1024）。测档位就必须只递档位。
SIZE_VARS = {"width", "height", "aspect_ratio", "megapixels"}


def base_values(model: dict, canvas: bool = True) -> dict:
    """填一份最小合法入参：prompt + 各参数默认值。"""
    values = {}
    for name, spec in (model.get("params") or {}).items():
        if name == "resolution":
            continue  # 虚拟参数，按档位单独测
        default = param_default(model, name)
        if default is not None:
            values[VALUE_ALIASES.get(name, name) if canvas else name] = default
    values.setdefault("prompt", PROMPTS.get(model["id"], "测试"))
    if "seed" in (model.get("params") or {}):
        values.setdefault("seed", 42)
    return values


def _round_to(value: float, multiple: int) -> int:
    return max(multiple, int(round(value / multiple)) * multiple)


def selector_size(megapixels: float, ratio: float, multiple: int = 32) -> tuple[int, int]:
    """复算 ComfyUI ResolutionSelector 的输出：total = mp×1024²，按比例求边再对齐网格。"""
    total = float(megapixels) * 1024 * 1024
    w = (total * ratio) ** 0.5
    h = w / ratio
    return _round_to(w, multiple), _round_to(h, multiple)


def parse_pixels(text: str) -> tuple[int, int] | None:
    try:
        a, b = str(text).lower().replace("×", "x").split("x")
        return int(float(a)), int(float(b))
    except Exception:
        return None


def landed_pixels(params: dict, model: dict) -> tuple[int, int] | None:
    """从组装出的节点表倒推「这次会出多大」——比看中间的 mp 数字可靠。"""
    req = (model.get("request") or {}).get("params") or {}
    # 路径 A：模板直接吃宽高（MOSS / 节点补丁）
    wh = None
    for name in ("width", "height"):
        at = req.get(name)
        if isinstance(at, str) and "." in at:
            node, field = at.split(".", 1)
            cell = (params.get(node) or {}).get(field)
            if isinstance(cell, (int, float)):
                wh = wh or {}
                wh[name] = int(cell)
    if wh and "width" in wh and "height" in wh:
        return wh["width"], wh["height"]
    # 路径 B：ResolutionSelector（画幅 + 百万像素）
    for node, inputs in params.items():
        if not isinstance(inputs, dict):
            continue
        if "aspect_ratio" in inputs and "megapixels" in inputs:
            mp = inputs.get("megapixels")
            ar = str(inputs.get("aspect_ratio") or "")
            ratio = 1.0
            for token in ar.replace("(", " ").replace(")", " ").split():
                if ":" in token:
                    try:
                        a, b = token.split(":")
                        ratio = float(a) / float(b)
                    except Exception:
                        pass
            if isinstance(mp, (int, float)) and ratio:
                return selector_size(mp, ratio)
    return None


def refs_for(model: dict, n_images: int = 0, n_audios: int = 0, n_videos: int = 0) -> dict:
    refs: dict = {}
    if n_images:
        refs["images"] = REF_IMAGES[:n_images]
    if n_audios:
        pool = [str(a.relative_to(ROOT)).replace("\\", "/")
                for a in sorted((ROOT / "assets" / "input").glob("*.mp3"))]
        refs["audios"] = [pool[i % len(pool)] for i in range(n_audios)] if pool else []
    if n_videos:
        pool = [str(v.relative_to(ROOT)).replace("\\", "/")
                for v in sorted((ROOT / "assets" / "input").glob("*.mp4"))]
        refs["videos"] = [pool[i % len(pool)] for i in range(n_videos)] if pool else []
    return refs


def class_of(model: dict) -> str:
    kind = str(model.get("kind") or "")
    if kind.startswith("video"):
        return "video"
    if kind == "upscale":
        return "upscale"
    return "image"


# ---------------------------------------------------------------- 静态矩阵


def _walk(obj, path=""):
    """把 params 里的 [node, slot] 引用与标量都展开成路径→值，便于断言。"""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk(v, f"{path}.{k}" if path else str(k))
    elif isinstance(obj, list):
        yield path, obj


def case_record(name: str, values: dict, refs: dict, status: int, body: dict,
                checks: list[dict], note: str = "") -> dict:
    return {
        "name": name,
        "values": values,
        "refs": {k: (v if isinstance(v, int) else len(v)) for k, v in (refs or {}).items()},
        "status": status,
        "ok": all(c["ok"] for c in checks) if checks else status == 200,
        "checks": checks,
        "note": note,
        "response": {k: body.get(k) for k in ("ok", "missing", "refs_used", "provided_slots", "detail")
                     if k in body},
        "filled": (body.get("filled") if isinstance(body, dict) else None),
        "params": (body.get("body", {}).get("params") if isinstance(body.get("body"), dict) else None),
    }


def check(ok: bool, desc: str, expect=None, actual=None) -> dict:
    row = {"ok": bool(ok), "desc": desc}
    if expect is not None:
        row["expect"] = expect
    if actual is not None:
        row["actual"] = actual
    return row


def static_cases(model: dict) -> list[dict]:
    mid = model["id"]
    cls = class_of(model)
    params = model.get("params") or {}
    req = model.get("request") or {}
    ref_spec = ((req.get("refs") or {}).get("images") or {})
    max_img = int(ref_spec.get("max") or 0)
    out: list[dict] = []

    base = base_values(model)
    # 只有编辑/超分/移除这类「必须给底图」的模板才把 0 张当缺参；
    # H3 支持纯文生（t2v），0 张是合法输入。
    needs_source = bool(ref_spec.get("direct")) or cls == "upscale"
    need_img = 1 if needs_source and max_img else 0
    # 明确要求源图的模板（direct 槽 / upscale）
    if mid in ("builtin/qwen21-turbo-inpaint", "builtin/qwen21-turbo-remove",
               "builtin/qwen21-turbo-outpaint", "builtin/upscale-esrgan",
               "builtin/upscale-vosr2-seedvr2"):
        need_img = 1
    if mid == "builtin/qwen21-turbo-edit":
        need_img = 1
        needs_source = True

    # 1) 基准：最小合法入参
    status, body = compose(cls, mid, base, refs_for(model, need_img))
    checks = [check(status == 200, "基准入参可组装", 200, status)]
    if status == 200:
        checks.append(check(body.get("missing") == [], "无缺必填", [], body.get("missing")))
        checks.append(check(bool(body.get("body", {}).get("params")), "产出 params 节点表"))
    out.append(case_record("基准提交", base, refs_for(model, need_img), status, body, checks))

    # 2) resolution 每档
    # 画布链路的档位是**前端先展开**成「画幅 + 清晰度 / 宽高」再递值的（服务端 compose
    # 不认虚拟参数 resolution）；应用页则由 gen_api.submit 里的 expand() 展开。两条都验：
    # 这里塞 option.vars 模拟客户端，实跑阶段再用产物像素反证。
    res = params.get("resolution") or {}
    for opt in res.get("options") or []:
        values = {**base, **(opt.get("vars") or {})}
        status, body = compose(cls, mid, values, refs_for(model, need_img))
        checks = [check(status == 200, f"档位 {opt['value']} 可组装", 200, status)]
        if status == 200:
            filled = body.get("filled") or {}
            want = opt.get("vars") or {}
            for key, value in want.items():
                actual = filled.get(key)
                if isinstance(value, (int, float)) and isinstance(actual, (int, float)):
                    same = abs(float(actual) - float(value)) < 1e-6
                    desc = f"{key} 按档位写入"
                    if not same:
                        desc += "（被步长/上下限夹过）"
                else:
                    same = str(actual) == str(value)
                    desc = f"{key} 按档位写入"
                checks.append(check(same, desc, value, actual))
            want_px = parse_pixels(opt.get("pixels") or opt.get("value"))
            got_px = landed_pixels(body.get("body", {}).get("params") or {}, model)
            checks.append(check(bool(want_px) and tuple(got_px or ()) == tuple(want_px),
                                "最终输出像素与界面标注一致",
                                list(want_px or []), list(got_px or [])))
            checks.append(check(body.get("missing") == [], "无缺必填", [], body.get("missing")))
        out.append(case_record(f"分辨率 {opt['value']}", values, refs_for(model, need_img),
                               status, body, checks))

    # 3) 每个非尺寸参数：min / max / 默认
    for name, spec in params.items():
        if name in ("resolution", "prompt", "seed"):
            continue
        if spec.get("type") == "select":
            continue
        probes = []
        if spec.get("min") is not None:
            probes.append(("最小", spec["min"]))
        if spec.get("max") is not None:
            probes.append(("最大", spec["max"]))
        default = param_default(model, name)
        if default is not None:
            probes.append(("默认", default))
        for tag, value in probes:
            key = VALUE_ALIASES.get(name, name)
            values = {**base, key: value}
            status, body = compose(cls, mid, values, refs_for(model, need_img))
            checks = [check(status == 200, f"{name}={value} 可组装", 200, status)]
            landed = None
            if status == 200:
                # 以 filled 为准：节点表只写「显式给过值」的输入，吃默认值时那里是空的
                filled = body.get("filled") or {}
                landed = filled.get(name)
                if landed is None:
                    landed = filled.get(VALUE_ALIASES.get(name, name))
                if landed is None:
                    landed = _find_landed(body.get("body", {}).get("params") or {},
                                          req.get(name), name)
                same = (abs(float(landed) - value) < 1e-6
                        if isinstance(value, (int, float)) and isinstance(landed, (int, float))
                        else str(landed) == str(value))
                checks.append(check(same, f"{name} 落到模板", value, landed))
            out.append(case_record(f"参数 {name}·{tag}={value}", values, refs_for(model, need_img),
                                   status, body, checks))

    # 4) 参考图槽位 0..max，及超限
    # 声明了 slots 的模板复用节点里已有的 LoadImage（写它的 image 输入），不另建节点
    creates_loaders = bool((ref_spec.get("loader") or {}).get("id_base")) and not ref_spec.get("slots")
    for n in range(0, max_img + 1):
        refs = refs_for(model, n)
        status, body = compose(cls, mid, base, refs)
        checks = []
        if needs_source and n < need_img:
            checks.append(check(status != 200 or bool(body.get("missing")),
                                f"只给 {n} 张应报缺参", "报错/缺参",
                                f"{status} {body.get('missing')}"))
        else:
            checks.append(check(status == 200, f"{n} 张可组装", 200, status))
            if status == 200:
                inner = body.get("body") or {}
                used = (body.get("refs_used") or {}).get("images")
                if used is None and n == 0:
                    used = 0
                checks.append(check(used == n, "refs_used 与提交数一致", n, used))
                slots = inner.get("provided_slots") or []
                checks.append(check(len(slots) == n, "provided_slots 数量一致", n, len(slots)))
                params_inner = inner.get("params") or {}
                if creates_loaders:
                    loaders = [k for k, v in params_inner.items()
                               if isinstance(v, dict) and v.get("class_type") == "LoadImage"]
                    checks.append(check(len(loaders) == n, "LoadImage 节点数一致", n, len(loaders)))
                    checks.append(check(n == 0 or len(set(slots)) == n,
                                        "槽名不重复（9 图不串位）", n, len(set(slots))))
                else:
                    # 编辑系模板复用已有 LoadImage：看「非空图片槽」个数
                    filled_slots = 0
                    for node, inputs in params_inner.items():
                        for key, val in (inputs or {}).items() if isinstance(inputs, dict) else []:
                            if key.endswith(".image") or key == "image":
                                if val:
                                    filled_slots += 1
                    checks.append(check(filled_slots >= n, "图片槽都已写入", f"≥{n}", filled_slots))
        out.append(case_record(f"参考图 {n} 张", base, refs, status, body, checks))

    for bucket, label in (("videos", "参考视频"), ("audios", "参考音频")):
        spec_b = ((req.get("refs") or {}).get(bucket) or {})
        mx_b = int(spec_b.get("max") or 0)
        # 接续类模板有个约定：只递 videos 桶时第 1 条会被提成「接续源」。
        # 要真正测 ref_videos 槽，就得显式给 context，否则测到的是提升逻辑。
        has_ctx = isinstance((req.get("refs") or {}).get("context"), dict)
        for n in range(1, mx_b + 1):
            refs = refs_for(model, need_img,
                            n_audios=n if bucket == "audios" else 0,
                            n_videos=n if bucket == "videos" else 0)
            if has_ctx and bucket == "videos":
                refs["context"] = [refs["videos"][0]]
            status, body = compose(cls, mid, base, refs)
            checks = [check(status == 200, f"{n} 个{label}可组装", 200, status)]
            if status == 200:
                used = (body.get("refs_used") or {}).get(bucket)
                checks.append(check(used == n, f"refs_used.{bucket} 一致", n, used))
                inner = (body.get("body") or {}).get("params") or {}
                kind = "LoadVideo" if bucket == "videos" else "LoadAudio"
                cnt = sum(1 for v in inner.values()
                          if isinstance(v, dict) and v.get("class_type") == kind)
                direct = [k for k, v in inner.items()
                          if isinstance(v, dict) and any(str(kk).endswith(("ref_video_0", "ref_audio_0"))
                                                         for kk in (v or {}))]
                checks.append(check(cnt >= n or bool(direct),
                                    f"{kind} 节点/槽位已写入", f"≥{n}", cnt))
                checks.append(check(body.get("missing") == [], "无缺必填", [], body.get("missing")))
            out.append(case_record(f"{label} {n} 个", base, refs, status, body, checks))
        if mx_b:
            refs = refs_for(model, need_img,
                            n_audios=mx_b + 1 if bucket == "audios" else 0,
                            n_videos=mx_b + 1 if bucket == "videos" else 0)
            if has_ctx and bucket == "videos":
                refs["context"] = [refs["videos"][0]]
            status, body = compose(cls, mid, base, refs)
            over = status != 200 or bool(body.get("detail"))
            out.append(case_record(f"{label} {mx_b + 1} 个（超限）", base, refs, status, body,
                                   [check(over, f"超过声明上限 {mx_b} 应拒绝", "4xx", status)]))

    if max_img:
        refs = refs_for(model, max_img + 1)
        if len(refs.get("images") or []) <= max_img:
            # 素材池不够时循环补齐：这条用例要验的是「超过上限是否被拒」，
            # 数量给不足会变成「刚好合法」而假通过。
            pool = list(refs.get("images") or [])
            while len(pool) <= max_img:
                pool.append(pool[len(pool) % max(1, len(REF_IMAGES))])
            refs["images"] = pool
        status, body = compose(cls, mid, base, refs)
        over_ok = status != 200 or bool(body.get("detail"))
        out.append(case_record(f"参考图 {max_img + 1} 张（超限）", base, refs, status, body,
                               [check(over_ok, f"超过声明上限 {max_img} 应拒绝", "4xx", status)],
                               note="" if over_ok else "声明上限与实际拦截不一致：多余参考图被静默接下"))

    # 5) 种子：随机 / 上界
    if "seed" in params:
        for tag, seed in (("随机 -1", -1), ("上界", 9007199254740991)):
            values = {**base, "seed": seed}
            status, body = compose(cls, mid, values, refs_for(model, need_img))
            checks = [check(status == 200, f"seed={seed} 可组装", 200, status)]
            out.append(case_record(f"种子 {tag}", values, refs_for(model, need_img), status, body, checks))

    return out


def _find_landed(params: dict, node_in, name: str):
    """从 params 节点表里找某个参数真正写进去的值。"""
    if not node_in:
        return None
    if isinstance(node_in, str) and "." in node_in:
        node, field = node_in.split(".", 1)
        cell = (params.get(node) or {}).get(field)
        return cell
    if isinstance(node_in, dict):
        at = node_in.get("at") or node_in.get("from")
        if isinstance(at, str) and "." in at:
            node, field = at.split(".", 1)
            return (params.get(node) or {}).get(field)
    return None


# ---------------------------------------------------------------- 实跑


def submit_live(mid: str, values: dict, refs: dict | None, tag: str,
                expect_px: str = "") -> dict:
    payload = {"model_id": mid, "prompt": values.get("prompt") or "", "params": values}
    if refs:
        payload["refs"] = refs
    def _count(v):
        if isinstance(v, (str, dict)):
            return 1
        return v if isinstance(v, int) else len(v)
    stamp = {"tag": tag, "model_id": mid, "values": values, "expect_px": expect_px,
             "refs": {k: _count(v) for k, v in (refs or {}).items()}}
    status, body = _req("POST", "/api/gen/tasks", payload, timeout=180)
    if status != 200:
        return {**stamp, "status": "submit_failed", "http": status, "error": body}
    task_id = (body.get("task_id") or body.get("id") or (body.get("task") or {}).get("task_id"))
    return {**stamp, "status": "queued", "task_id": task_id}


def _probe_output(path: Path) -> dict:
    """产物真实尺寸 / 时长：报告的「实际效果」不能只放一张缩略图。"""
    info: dict = {}
    if not path.exists():
        return {"exists": False}
    info["bytes"] = path.stat().st_size
    suf = path.suffix.lower()
    if suf in (".png", ".jpg", ".jpeg", ".webp"):
        try:
            from PIL import Image
            with Image.open(path) as im:
                info["size"] = list(im.size)
        except Exception:
            pass
    elif suf in (".mp4", ".webm", ".mov"):
        import re
        import subprocess
        try:
            out = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(path)],
                                 capture_output=True, text=True, timeout=30).stderr
            hit = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", out)
            if hit:
                info["size"] = [int(hit.group(1)), int(hit.group(2))]
            dur = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", out)
            if dur:
                info["seconds"] = round(int(dur.group(1)) * 3600 + int(dur.group(2)) * 60
                                        + float(dur.group(3)), 2)
        except Exception:
            pass
    return info


def poll(task: dict, limit_s: int = 1800) -> dict:
    task_id = task.get("task_id")
    started = time.time()
    while time.time() - started < limit_s:
        status, body = _req("GET", f"/api/gen/tasks/{task_id}", timeout=60)
        if status != 200:
            time.sleep(3)
            continue
        state = str(body.get("status") or "")
        if state in ("succeeded", "failed", "canceled", "cancelled"):
            result = body.get("result_preview") or body.get("result") or {}
            probe = []
            urls = list(result.get("images") or []) + list(result.get("videos") or [])
            for item in result.get("items") or []:
                if isinstance(item, dict) and item.get("url"):
                    urls.append(item["url"])
            seen = set()
            for item in urls:
                rel = str(item).split("/assets/", 1)[-1]
                if rel in seen:
                    continue
                seen.add(rel)
                local = ROOT / "assets" / rel
                probe.append({"path": str(local), **_probe_output(local)})
            want = parse_pixels(task.get("expect_px") or "")
            got = (probe[0].get("size") if probe else None) or None
            px_ok = (tuple(got) == tuple(want)) if (want and got) else None
            task.update({
                "px_ok": px_ok,
                "status": state,
                "run_s": body.get("run_s"),
                "elapsed_s": round(time.time() - started),
                "error": body.get("error") or "",
                "result": result,
                "outputs": probe,
            })
            return task
        time.sleep(4)
    task["status"] = "timeout"
    return task


def live_matrix(models: dict, only: str = "") -> list[dict]:
    """实跑取样：尺寸全档 + 编辑系槽位 + 超分 + 每个 H3 一条。

    图片档位全跑（用户要求「比例、分辨率都严格测」）；视频每条只跑最短时长，
    但 9 图槽位单独跑一条，验证多图喂进去不串。
    这里传 `resolution` 而不是展开后的 vars —— 与模型应用页/外部脚本同一条路径，
    展开逻辑也一并被测到。
    """
    plan: list[tuple[str, dict, dict, str, str]] = []

    def want(group: str) -> bool:
        return not only or only == group

    if want("image"):
        for mid in ("builtin/qwen21-turbo-t2i", "builtin/moss-t2i"):
            model = models[mid]
            base = base_values(model)
            for opt in (model["params"]["resolution"].get("options") or []):
                vals = {k: v for k, v in base.items() if k not in SIZE_VARS}
                vals.update({"resolution": opt["value"], "seed": 20261122})
                plan.append((mid, vals, {}, f"档位 {opt['value']}", opt.get("pixels") or ""))

        # 编辑：1/2/3 图
        model = models["builtin/qwen21-turbo-edit"]
        base = base_values(model)
        for n in (1, 2, 3):
            plan.append((model["id"], {**base, "seed": 101 + n, "megapixels": 1.0},
                         {"images": REF_IMAGES[:n]}, f"参考图 {n} 张", ""))

        # 局部重绘 / 移除：图 + alpha 遮罩
        for mid in ("builtin/qwen21-turbo-inpaint", "builtin/qwen21-turbo-remove"):
            model = models[mid]
            base = base_values(model)
            plan.append((mid, {**base, "seed": 301, "c_max_size": 2048},
                         {"images": ["data/tmp/builtin_audit/assets/inpaint_src.png"]}, "带遮罩的源图", ""))

        # 扩图：四边不同组合
        model = models["builtin/qwen21-turbo-outpaint"]
        base = base_values(model)
        for pads, tag in (((20, 20, 20, 20), "四边 20%"),
                          ((0, 0, 60, 0), "仅下方 60%"),
                          ((-30, -30, 80, 40), "左 -30 右 -30 上 80 下 40")):
            vals = {**base, "seed": 401, "c_max_size": 2048,
                    "c_pad_left": pads[0], "c_pad_right": pads[1],
                    "c_pad_top": pads[2], "c_pad_bottom": pads[3]}
            plan.append((model["id"], vals, {"images": REF_IMAGES[:1]}, f"扩图 {tag}", ""))

    if want("upscale"):
        plan.append(("builtin/upscale-esrgan", {}, {"images": REF_IMAGES[:1]}, "ESRGAN 4x", ""))
        if "builtin/upscale-vosr2-seedvr2" in models:
            plan.append(("builtin/upscale-vosr2-seedvr2", {"c_long_side": 2048},
                         {"images": REF_IMAGES[:1]}, "VOSR2 长边 2048", "长边 2048"))

    if want("h3") or only == "anchor":
        for mid in ("builtin/h3-lossless", "builtin/h3-anchor", "builtin/h3-lipsync",
                    "builtin/h3-lipsync-anchor", "builtin/h3-full-single"):
            if mid not in models:
                continue
            if only == "anchor" and "anchor" not in mid:
                continue
            model = models[mid]
            base = base_values(model)
            # 应用页的 H3 引擎只认 duration_seconds，且未知参数直接 400（不像画布
            # compose 认 duration）——两条链路的参数名不同，这条也得测出来。
            base.pop("duration", None)
            base["duration_seconds"] = 1
            base["seed"] = 777
            refs = {"images": REF_IMAGES[:1]}
            if "anchor" in mid:
                # 接续类模板的 context_video 是必填：拿一段真实的 H3 产物当上一段
                vids = sorted((ROOT / "assets" / "input").glob("*.mp4"))
                if vids:
                    # 引擎读 refs.context_video（单个），不是画布那层的 refs.context 数组
                    refs["context_video"] = str(vids[0].relative_to(ROOT)).replace("\\", "/")
            if "lipsync" in mid:
                audios = sorted((ROOT / "assets" / "input").glob("*.mp3"))
                if audios:
                    refs["audios"] = [str(audios[0].relative_to(ROOT)).replace("\\", "/")]
            plan.append((mid, base, refs, "1 秒 · 1 图", ""))

        for mid in ("builtin/h3-lossless", "builtin/h3-anchor"):
            if mid not in models:
                continue
            if only == "anchor" and "anchor" not in mid:
                continue
            model = models[mid]
            base = base_values(model)
            base.pop("duration", None)
            base["duration_seconds"] = 1
            base["seed"] = 888
            refs9: dict = {"images": REF_IMAGES[:9]}
            if "anchor" in mid:
                vids = sorted((ROOT / "assets" / "input").glob("*.mp4"))
                if vids:
                    refs9["context_video"] = str(vids[0].relative_to(ROOT)).replace("\\", "/")
            plan.append((mid, base, refs9, "1 秒 · 9 图槽位", ""))

    rows = []
    for mid, vals, refs, tag, expect in plan:
        task = submit_live(mid, vals, refs, tag, expect)
        if task.get("status") == "queued":
            task = poll(task)
        rows.append(task)
        got = ", ".join(f"{o.get('size')}" for o in (task.get("outputs") or []))
        print(f"[live] {mid} {tag} → {task.get('status')} {task.get('run_s')}s 产物 {got}", flush=True)
    return rows


# ---------------------------------------------------------------- 报告


def _thumb(path: Path, width: int = 560) -> str:
    try:
        from PIL import Image
    except Exception:
        return ""
    try:
        im = Image.open(path).convert("RGB")
        ratio = width / im.width
        im = im.resize((width, max(1, int(im.height * ratio))), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=82)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception:
        return ""


def _first_frame(video: Path) -> Path | None:
    out = MEDIA / (video.stem + ".jpg")
    if out.exists():
        return out
    import subprocess
    try:
        subprocess.run(["ffmpeg", "-y", "-ss", "0.2", "-i", str(video), "-frames:v", "1",
                        "-vf", "scale=560:-1", str(out)],
                       check=True, capture_output=True, timeout=60)
        return out
    except Exception:
        return None


def build_report(static_rows: dict, live_rows: list[dict], models: dict) -> Path:
    OUT.mkdir(parents=True, exist_ok=True)

    def esc(text) -> str:
        return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))

    total = sum(len(v) for v in static_rows.values())
    failed = sum(1 for v in static_rows.values() for c in v if not c["ok"])
    live_ok = sum(1 for r in live_rows if r.get("status") == "succeeded")
    live_fail = [r for r in live_rows if r.get("status") != "succeeded"]

    blocks = []
    for mid, rows in static_rows.items():
        model = models.get(mid) or {}
        params = model.get("params") or {}
        passed = all(r["ok"] for r in rows)
        parts = [f"""
        <section class="tpl">
          <h2>{esc(model.get('label') or mid)} <code>{esc(mid)}</code></h2>
          <p class="meta">类别 {esc(model.get('kind'))} · 工作流 <code>{esc(model.get('workflow'))}</code>
             · 参数 {len(params)} 项 · 静态用例 {len(rows)} 条 ·
             <b class="{'ok' if passed else 'bad'}">
             {'全部通过' if passed else str(sum(1 for r in rows if not r['ok'])) + ' 条未通过'}</b></p>
          <table>
            <thead><tr><th style="width:24%">用例</th><th style="width:28%">入参</th><th>断言</th><th style="width:8%">结果</th></tr></thead>
            <tbody>"""]
        for row in rows:
            vals = ", ".join(f"{k}={v}" for k, v in (row["values"] or {}).items()
                             if k not in ("prompt",))
            if row.get("refs"):
                vals += " · refs " + ", ".join(f"{k}×{v}" for k, v in row["refs"].items())
            checks = "<br>".join(
                f"<span class={'ok' if c['ok'] else 'bad'}>{'✓' if c['ok'] else '✗'}</span> {esc(c['desc'])}"
                + (f" <i>期望 {esc(c.get('expect'))} / 实际 {esc(c.get('actual'))}</i>"
                   if not c["ok"] else "")
                for c in row["checks"])
            parts.append(f"""<tr class="{'pass' if row['ok'] else 'fail'}">
                <td>{esc(row['name'])}{f'<div class="note">{esc(row["note"])}</div>' if row.get('note') else ''}</td>
                <td class="mono">{esc(vals)[:220]}</td>
                <td>{checks}</td>
                <td><b class="{'ok' if row['ok'] else 'bad'}">{'PASS' if row['ok'] else 'FAIL'}</b></td>
              </tr>""")
        parts.append("</tbody></table></section>")
        blocks.append("\n".join(parts))

    live_cards = []
    for row in live_rows:
        res = row.get("result") or {}
        # 视频产物在 result.videos，不在 images 里：只读 images 会让 H3 卡片全是「无产物」
        preview = list(res.get("images") or []) + list(res.get("videos") or [])
        media_html = ""
        for item in preview[:2]:
            rel = str(item).split("/assets/", 1)[-1]
            local = ROOT / "assets" / rel
            if not local.exists():
                local = ROOT / "data" / rel
            if local.suffix.lower() in (".mp4", ".webm", ".mov"):
                frame = _first_frame(local)
                poster = _thumb(frame) if frame else ""
                cap = esc(local.name)
                info = next((o for o in row.get("outputs") or []
                             if Path(o.get("path", "")).name == local.name), {})
                if info.get("seconds"):
                    cap += f" · {info['seconds']}s · {info.get('size')}"
                MEDIA.mkdir(parents=True, exist_ok=True)
                dst = MEDIA / local.name
                if not dst.exists():
                    import shutil
                    try:
                        shutil.copy2(local, dst)
                    except OSError:
                        pass
                if dst.exists():
                    attr = f' poster="{poster}"' if poster else ""
                    media_html += (f'<figure><video controls preload="metadata"{attr} '
                                   f'src="media/{local.name}"></video>'
                                   f'<figcaption>{cap}</figcaption></figure>')
                elif poster:
                    media_html += (f'<figure><img src="{poster}">'
                                   f'<figcaption>{cap}</figcaption></figure>')
            else:
                src = _thumb(local) if local.exists() else ""
                media_html += (f'<figure><img src="{src}"><figcaption>{esc(local.name)}</figcaption></figure>'
                               if src else "")
        if len(preview) > 2:
            media_html += (f'<p class="meta">该模板产物是帧序列：共 {len(preview)} 帧'
                           f'（此处只列前 2 帧）</p>')
        vals = row.get("values") or {}
        prompt = str(vals.get("prompt") or "")
        shown = ", ".join(f"{k}={v}" for k, v in vals.items() if k != "prompt")
        got = next((o.get("size") for o in row.get("outputs") or [] if o.get("size")), None)
        px = row.get("px_ok")
        px_html = ""
        if row.get("expect_px") and got:
            if parse_pixels(str(row.get("expect_px"))):
                px_html = (f'<span class="{"ok" if px else "bad"}">期望 {esc(row["expect_px"])} / '
                           f'实际 {got[0]}×{got[1]} {"✓" if px else "✗"}</span> ')
            else:
                # 「长边 2048」这类约束不是 WxH，只报实测值，不判对错
                px_html = (f'<span class="ok">要求 {esc(row["expect_px"])} / '
                           f'实际 {got[0]}×{got[1]}</span> ')
        live_cards.append(f"""
        <div class="card {'pass' if row.get('status')=='succeeded' and px is not False else 'fail'}">
          <h3>{esc(row['model_id'])} <span class="tag">{esc(row['tag'])}</span></h3>
          <p class="meta">状态 <b>{esc(row.get('status'))}</b> · 耗时 {esc(row.get('run_s') or row.get('elapsed_s'))}s
             {('· <b class="bad">' + esc(str(row.get('error'))[:180]) + '</b>') if row.get('error') else ''}</p>
          <p class="meta">{px_html}{esc(shown)}</p>
          <p class="prompt">{esc(prompt)[:420]}</p>
          <div class="shots">{media_html or '<span class="muted">无产物</span>'}</div>
        </div>""")

    html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>内置工作流全参数测试报告</title>
<style>
:root {{ --bg:#0f1115; --panel:#171a21; --line:#262b35; --fg:#e8ebf0; --dim:#98a1b0;
        --ok:#3ecf8e; --bad:#ff6b6b; --accent:#7aa2ff; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; padding:32px 40px 80px; background:var(--bg); color:var(--fg);
  font:14px/1.65 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif; }}
h1 {{ font-size:26px; margin:0 0 6px; }}
h2 {{ font-size:18px; margin:34px 0 6px; }}
h3 {{ font-size:15px; margin:0 0 4px; }}
code {{ font-family:ui-monospace,Consolas,monospace; font-size:12.5px; color:#b9c6e4; }}
.summary {{ display:flex; gap:14px; margin:18px 0 8px; flex-wrap:wrap; }}
.kpi {{ background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:12px 18px; }}
.kpi b {{ display:block; font-size:22px; }}
.tpl {{ margin-top:10px; }}
.meta {{ color:var(--dim); font-size:12.5px; }}
table {{ width:100%; border-collapse:collapse; margin:10px 0 6px;
  background:var(--panel); border:1px solid var(--line); border-radius:10px; overflow:hidden; }}
th,td {{ padding:8px 10px; border-bottom:1px solid var(--line); vertical-align:top; text-align:left; }}
th {{ background:#1c2028; font-size:12px; color:var(--dim); font-weight:600; }}
tr:last-child td {{ border-bottom:none; }}
tr.fail td {{ background:#2a1618; }}
.mono {{ font-family:ui-monospace,Consolas,monospace; font-size:12px; color:#c8d3ea; }}
.ok {{ color:var(--ok); }} .bad {{ color:var(--bad); }}
.note {{ color:var(--dim); font-size:11.5px; }}
.cards {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(320px,1fr)); gap:16px; margin-top:12px; }}
.card {{ background:var(--panel); border:1px solid var(--line); border-radius:12px; padding:14px; }}
.card.fail {{ border-color:#5c2a2e; }}
.card .tag {{ font-size:11px; color:var(--dim); border:1px solid var(--line); border-radius:20px; padding:1px 8px; }}
.shots {{ display:flex; gap:10px; flex-wrap:wrap; margin-top:8px; }}
figure {{ margin:0; }}
figure img {{ width:100%; max-width:260px; border-radius:8px; border:1px solid var(--line); display:block; }}
figcaption {{ color:var(--dim); font-size:11px; margin-top:4px; word-break:break-all; }}
.muted {{ color:var(--dim); }}
ul.notes {{ margin:8px 0 0 18px; padding:0; }}
ul.notes li {{ margin:6px 0; color:#cfd8ea; }}
.prompt {{ background:#11141a; border:1px solid var(--line); border-left:3px solid var(--accent);
  border-radius:6px; padding:7px 10px; font-size:12.5px; color:#cfd8ea; margin:6px 0 8px; }}
</style></head><body>
<h1>内置工作流全参数测试报告</h1>
<p class="meta">生成于 {time.strftime('%Y-%m-%d %H:%M:%S')} · 应用 {esc(APP)} · ComfyUI 127.0.0.1:8188</p>
<div class="summary">
  <div class="kpi"><b>{len(static_rows)}</b>内置模板</div>
  <div class="kpi"><b>{total}</b>静态用例</div>
  <div class="kpi"><b class="{'ok' if not failed else 'bad'}">{total - failed}/{total}</b>静态通过</div>
  <div class="kpi"><b class="{'ok' if not live_fail else 'bad'}">{live_ok}/{len(live_rows)}</b>实跑成功</div>
</div>
<h2>一、测试范围与方法</h2>
<ul class="notes">
  <li><b>对象</b>：{len(models)} 条内置模板（含 1 条界面隐藏、仍可提交的；含 1 条不随安装包发布的）。</li>
  <li><b>静态矩阵</b>：走真实的组装链路 <code>POST /api/canvas/resources/compose</code>，
      逐条核对「用户填的值 → 模板节点输入」。覆盖每个分辨率档位、每个数值参数的最小/最大/默认、
      参考图 0…上限 与 上限+1、种子边界。判据是<b>最终输出像素</b>（按 ResolutionSelector 公式复算），
      不是中间的百万像素数字。</li>
  <li><b>实跑取样</b>：走 <code>POST /api/gen/tasks</code>（与模型应用页同一条路径，不是捷径），
      图片模板全档位真出图，编辑系验证 1/2/3 图与带 alpha 遮罩的源图，H3 每条出 1 秒短片，
      另跑 9 图槽位专项；产物从 <code>/assets/output</code> 读回真实尺寸/时长。</li>
  <li><b>环境</b>：源码服务 <code>{esc(APP)}</code> + ComfyUI 127.0.0.1:8188（RTX 5070 Ti）。</li>
</ul>

<h2>二、静态矩阵（全参数 / 全档位 / 全槽位）</h2>
<p class="meta">每条用例都走真实组装链路（/api/canvas/resources/compose），核对参数是否落到模板声明的节点输入上；不消耗显存。</p>
{''.join(blocks)}
<h2>三、实跑取样（真实出图 / 出片）</h2>
<p class="meta">图片模板按全档位跑；编辑系验证 1/2/3 图与遮罩；H3 每条跑最短时长验证链路，另跑 9 图槽位专项。</p>
<div class="cards">{''.join(live_cards)}</div>

<h2>四、本轮发现与修复</h2>
<table>
  <thead><tr><th style="width:22%">问题</th><th style="width:34%">现象（实测）</th><th>根因与修法</th></tr></thead>
  <tbody>
    <tr><td><b>生图档位大一号</b></td>
      <td>选 16:9 · 1K（界面写 1024×576），实际出 1056×576；1:1 选 1024×1024 出 1024×1024 才碰巧对。</td>
      <td>档位的「百万像素」按 1e6 换算，而 <code>ResolutionSelector</code> 的 total 是 <code>mp×1024²</code>。
          修：档位表新增 <code>submit_mp</code>（1024² 口径）专供提交，显示仍用 1e6 口径。</td></tr>
    <tr><td><b>参考图超上限被静默接下</b></td>
      <td>H3 声明最多 9 张，给 10 张仍返回 200 并生成第 10 个加载节点；qwen 编辑声明 3 张，给 4 张也不报错。</td>
      <td>组装层从不看 <code>refs.*.max</code>。修：<code>_build_refs</code> 按声明上限拦，返回 400
          「最多 9 张参考图，现在给了 10 张」。</td></tr>
    <tr><td><b>部分参数在应用页不生效</b></td>
      <td>VOSR2 选长边 1024 提交，模板里仍是 4096。</td>
      <td>声明 <code>{{"from": ...}}</code> 的参数只读画布节点字段，节点上没有就不回落入参。
          修：节点没有该字段时回落 <code>values</code>。</td></tr>
    <tr><td><b>时长回报与实际出片差一格</b></td>
      <td>请求 1 秒，模板实出 39 帧（24fps 下 1.63s）；接口回报的却是 22 帧（0.92s）。</td>
      <td>模板里的 <code>ComfyMathExpression</code> 是「向上对齐 17k+5」，引擎的
          <code>timing.frames_for</code> 写的是「取最近的 17k+5」——8 秒这种正好落格的值两条一致，
          1 秒就分叉。修：引擎改用与模板同一条公式（1→39、8→192、12→294 三个锚点已覆盖）。</td></tr>
    <tr><td><b>隐藏的内置取不到</b></td>
      <td>体检脚本按 <code>/api/gen/models</code> 只拿到 12 条，漏掉界面上被隐藏、但依然能提交的那条。</td>
      <td>目录接口没有取全量的开关。修：新增 <code>include_hidden</code> 查询参数（默认行为不变）。</td></tr>
  </tbody>
</table>

<h2>五、使用注意（不是缺陷，但会踩）</h2>
<ul class="notes">
  <li><b>H3 的参数名两条链路不同</b>：画布组装认 <code>duration</code>，模型应用页的 H3 引擎只认
      <code>duration_seconds</code>，且未知参数直接 400。按目录参数名递交是安全的，按画布名递交给应用页会报错。</li>
  <li><b>显式参数优先于档位</b>：同时递 <code>resolution</code> 与 <code>width/height/aspect_ratio/megapixels</code>
      时，后者覆盖前者（档位静默失效）。只递档位，或先改档位再改数值。</li>
  <li><b>接续类的成片比请求时长短</b>：同是 1 秒，单采模板出 1.63s、接续模板出 0.71s——
      接续会裁掉与上一段重叠的帧，只交付新增部分。排时间线要按成片时长算，别按请求时长算。</li>
  <li><b>接续类模板的第 1 条视频会被提成接续源</b>：画布只递 images/videos/audios 三个桶，
      所以 WF-15/WF-16 会把 videos 的第 1 条当 <code>context_video</code>，其余才进参考视频槽。
      想用满 3 个参考视频槽，就要在接续槽上单独选一条（或改用应用页的参数名）。</li>
  <li><b>只按总像素缩放的模板不摆比例</b>：qwen 重绘 / 移除系输出宽高比跟随底图，界面不给画幅下拉；
      多图编辑自 2026-11-24 起已把宽高落到输出 latent，选比例会真正生效，参考图只按「参考图百万像素」缩放。</li>
</ul>
</body></html>"""
    path = OUT / "report.html"
    path.write_text(html, encoding="utf-8")
    return path


# ---------------------------------------------------------------- 入口


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", default="static", choices=["static", "live", "report", "all"])
    ap.add_argument("--only", default="", help="live 阶段只跑某类：image / upscale / h3")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)

    models = load_models()
    print(f"内置模板 {len(models)} 个：{', '.join(models)}")

    if args.phase in ("static", "all"):
        rows = {}
        for mid, model in models.items():
            cases = static_cases(model)
            rows[mid] = cases
            bad = [c["name"] for c in cases if not c["ok"]]
            print(f"[static] {mid} {len(cases)} 条，未通过 {len(bad)}"
                  + (f" → {bad[:4]}" if bad else ""), flush=True)
        (OUT / "static.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")

    if args.phase in ("live", "all"):
        rows = live_matrix(models, args.only)
        path = OUT / "live.json"
        merged: list[dict] = []
        if path.exists():
            try:
                merged = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                merged = []
        # 分批跑（image / upscale / h3）不能互相覆盖：按「模板 + 用例名」去重合并
        keep = {(r.get("model_id"), r.get("tag")) for r in rows}
        merged = [r for r in merged if (r.get("model_id"), r.get("tag")) not in keep] + rows
        path.write_text(json.dumps(merged, ensure_ascii=False, indent=1), encoding="utf-8")

    if args.phase in ("report", "all"):
        static_rows = json.loads((OUT / "static.json").read_text(encoding="utf-8")) if (OUT / "static.json").exists() else {}
        live_rows = json.loads((OUT / "live.json").read_text(encoding="utf-8")) if (OUT / "live.json").exists() else []
        path = build_report(static_rows, live_rows, models)
        print(f"报告：{path}")


if __name__ == "__main__":
    main()
