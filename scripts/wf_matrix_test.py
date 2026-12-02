# -*- coding: utf-8 -*-
"""全部内置工作流的提交矩阵内测（离线，不需要 GPU）。

为什么要有这个脚本：2026-11-21 一天里连出四个「某个工作流悄悄跑错」的事故——
多图编辑只送一张、数组顺序错位、提示词语法不对、没连的槽留着模板样图。四次都是
单点复现、单点修，修完没有任何东西保证别的模板没有同一个病。这个脚本把
「每个模板 × 每种素材组合」都组装一遍，然后按同一套不变量体检。

检查项（每一项都对应过一次真实事故或一个必然的坑）：

  L1 连线悬空：`[节点号, 槽]` 指向不存在的节点（摘槽摘过头）
  L2 节点类不存在：模板带了本机没装的插件
  L3 必填输入被摘掉：模板本来有、组装后没了（例如 TextEncode 少了 image_3）
  L4 空值输入：`None` 写进模板原本有值的输入（清槽清成 null）
  L5 素材丢失：用户传了 N 张，最终图里只有 M < N 张
  L6 顺序错位：第 i 张素材没有落在第 i 个槽（P1..Pn 与 <Picture N> 对不上）
  L7 模板样图泄漏：没传的槽仍指着模板自带的示例文件名
  L8 提示词语法：Qwen 系模板里还留着 `<Picture N>`（会被当正文编码）
  L9 槽名条目没解包：`{slot, url}` 被 `str()` 成文件名写进 LoadImage
  L10 控件输入接了连线：`LoadImage.image` 拿到 `[节点,0]`，ComfyUI 会把它解析成 None

两条提交通道都测，因为它们落槽的代码不是同一份：

  compose  —— 画布视频卡片 / 图片卡片走 `/api/canvas/resources/compose`
  narrow   —— 接了「模型」的画布节点被改写成 `/api/gen/tasks`（gen_api._local_request）

compose 还要多测一遍：同一份素材**带槽名、逆序**发（前端多图补齐就是发 `{slot, url}`）。
解包和认槽名任一没做对，L6/L9 立刻挂。

用法：
    python scripts/wf_matrix_test.py            # 全量
    python scripts/wf_matrix_test.py --app builtin/qwen21-turbo-edit
    python scripts/wf_matrix_test.py -v         # 打印每个场景
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import comfy, config, gen_api, gen_catalog, resource_spec, workflows  # noqa: E402

SPEC = ROOT / "workflows/_spec/builtin_apps.json"
MEDIA_FIELDS = {"LoadImage": "image", "LoadAudio": "audio", "LoadVideo": "file",
                "LoadImageGoohai": "image"}
BUCKETS = ("images", "videos", "audios")
KIND_OF_BUCKET = {"images": "image", "videos": "video", "audios": "audio"}
SUFFIX = {"image": ".png", "video": ".mp4", "audio": ".wav"}
MISSING = object()


class Report:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def add(self, app: str, path: str, scenario: str, code: str, detail: str) -> None:
        self.rows.append({"app": app, "path": path, "scenario": scenario,
                          "code": code, "detail": detail})

    def codes(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for row in self.rows:
            out[row["code"]] = out.get(row["code"], 0) + 1
        return dict(sorted(out.items()))


def _apps() -> list[dict]:
    return json.loads(SPEC.read_text(encoding="utf-8"))["apps"]


# ------------------------------------------------------------------ 小工具

def _at(node_inputs: Any, path: str) -> Any:
    """取节点输入。ComfyUI 的 autogrow 组是**扁平点号键**（`ref_images.ref_image_0`），
    所以先按整串查，再退到嵌套 dict。"""
    if not isinstance(node_inputs, dict):
        return MISSING
    if path in node_inputs:
        return node_inputs[path]
    cur: Any = node_inputs
    for part in str(path).split("."):
        if not isinstance(cur, dict) or part not in cur:
            return MISSING
        cur = cur[part]
    return cur


def _is_link(value: Any) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and not isinstance(value[0], bool)
            and isinstance(value[0], (str, int)))


def _links_in(value: Any) -> list[str]:
    out: list[str] = []
    if _is_link(value):
        out.append(str(value[0]))
    elif isinstance(value, dict):
        for sub in value.values():
            out.extend(_links_in(sub))
    elif isinstance(value, list):
        for sub in value:
            out.extend(_links_in(sub))
    return out


def _media_name(wf: dict, value: Any) -> Optional[str]:
    """槽位值 → 素材文件名（直写文件名，或沿连线找到 loader 的媒体字段）。"""
    if value is MISSING or value is None:
        return None
    if isinstance(value, str):
        return value or None
    if _is_link(value):
        node = wf.get(str(value[0])) or {}
        field = MEDIA_FIELDS.get(str(node.get("class_type") or ""))
        if field:
            name = (node.get("inputs") or {}).get(field)
            if isinstance(name, str) and name:
                return name
        upstream = (node.get("inputs") or {}).get("video")
        if _is_link(upstream):
            up = wf.get(str(upstream[0])) or {}
            name = (up.get("inputs") or {}).get("file")
            if isinstance(name, str) and name:
                return name
    return None


_BUCKET_NAMES = {
    "images": ("ref_image_", "input_image", "first_frame", "last_frame"),
    "videos": ("ref_video_", "source_video", "context_video"),
    "audios": ("ref_audio_", "source_audio", "drive_audio"),
}

# 走专用 ref 桶的变量（目前只有接续源 `context_video`）。它们虽然也是视频，
# 但不参与 P1..Pn 的编号，混进 videos 桶会让第 1 个「参考视频」被当成接续源，
# 后续每个槽位全体错位一格。
_DEDICATED: set[str] = set()


def _bucket_of(name: str, entry: dict) -> str:
    """素材变量属于哪个桶：先看契约声明的 slot.kind，再看变量名前缀。"""
    if str(name) in _DEDICATED:
        return ""
    slot_kind = str(((entry.get("def") or {}).get("slot") or {}).get("kind") or "")
    for bucket, kind in KIND_OF_BUCKET.items():
        if slot_kind in (kind, "ref_" + kind):
            return bucket
    for bucket, prefixes in _BUCKET_NAMES.items():
        if str(name).startswith(prefixes):
            return bucket
    return ""


def _slot_rows(entries: dict, bucket: str) -> list[tuple[str, dict]]:
    """某类素材的槽位清单，顺序 = 契约声明顺序（也就是 <Picture N> 的 N）。"""
    return [(name, entry) for name, entry in entries.items()
            if _bucket_of(name, entry) == bucket]


# ------------------------------------------------------------------ 体检

WIDGET_TYPES = {"STRING", "INT", "FLOAT", "BOOLEAN", "COMBO"}


def _input_spec(meta: dict, key: str):
    """从 object_info 里取某个输入的类型声明（先按全名，再按 autogrow 的组名）。"""
    decl = (meta or {}).get("input") or {}
    for section in ("required", "optional"):
        block = decl.get(section) or {}
        if key in block:
            return block[key]
        base = str(key).split(".")[0]
        if base in block:
            return block[base]
    return None


def _is_widget_input(meta: dict, key: str, inputs: Optional[dict] = None) -> bool:
    """这个输入是控件（文件名 / 数字 / 枚举），还是能接线的插座。

    ComfyUI 的 `LoadImage.image` 是 COMBO（可选文件列表）——控件，不接受连线。
    往控件里写 `[节点, 0]`，校验阶段会把值解析成 None。
    """
    spec = _input_spec(meta, key)
    if not isinstance(spec, (list, tuple)) or not spec:
        return False
    kind = spec[0]
    if isinstance(kind, list):
        return True                      # COMBO：选项列表本身就是控件
    return str(kind).upper() in WIDGET_TYPES


def _validate(wf: dict, template: dict, info: dict, report: Report, app: str,
              path: str, scenario: str) -> None:
    for node_id, body in wf.items():
        if not isinstance(body, dict):
            continue
        cls = str(body.get("class_type") or "")
        inputs = body.get("inputs") or {}
        old = (template.get(node_id) or {}).get("inputs") or {}
        meta = info.get(cls)
        if not meta and cls:
            report.add(app, path, scenario, "L2", f"节点 {node_id} 的类 {cls} 本机没有")
            continue
        for key, value in inputs.items():
            if value is None and old.get(key) is not None:
                report.add(app, path, scenario, "L4", f"节点 {node_id}.{key} 被写成 null")
            for link in _links_in(value):
                if link not in wf:
                    report.add(app, path, scenario, "L1",
                               f"节点 {node_id}.{key} 连到不存在的节点 {link}")
            if _links_in(value) and _is_widget_input(meta, key, inputs) \
                    and not _links_in(old.get(key)):
                # 控件输入不接受连线：ComfyUI 会把它解析成 None，报一句
                # `'NoneType' object has no attribute 'endswith'`，界面上只看到
                # 「没有可交付的文件输出」。LoadImage.image 写成 [节点,0] 就是这么来的。
                # 模板原本就是连线的不算（那些字段其实带 socket 变体，是模板自己的接法）。
                report.add(app, path, scenario, "L10",
                           f"节点 {node_id}({cls}).{key} 是控件输入，却被写成连线 {value}")
        required = (meta.get("input") or {}).get("required") or {}
        for name in required:
            if name in inputs:
                continue
            if any(key.startswith(name + ".") for key in inputs):
                continue            # autogrow 分组：images.image_1 也算 images 在
            if name in old or any(key.startswith(name + ".") for key in old):
                report.add(app, path, scenario, "L3",
                           f"节点 {node_id}({cls}) 的必填 {name} 被摘掉了")


def _check_slots(wf: dict, template: dict, entries: dict, provided: dict[str, list[str]],
                 report: Report, app: str, path: str, scenario: str,
                 skip: Optional[set] = None) -> None:
    skip = skip or set()
    for bucket, names in provided.items():
        rows = _slot_rows(entries, bucket)
        for index, (name, entry) in enumerate(rows):
            if name in skip:
                continue        # 由专用通道递进来的变量（如接续源视频），不走 P1..Pn
            if index >= len(names) and not names:
                continue
            node_inputs = (wf.get(str(entry["node"])) or {}).get("inputs") or {}
            got = _media_name(wf, _at(node_inputs, str(entry["input"])))
            if index < len(names):
                want = names[index]
                if got != want:
                    report.add(app, path, scenario, "L6",
                               f"{name} 期望 {want}，实际 {got or '空'}")
                continue
            was = _media_name(template, _at(
                (template.get(str(entry["node"])) or {}).get("inputs") or {},
                str(entry["input"])))
            if got and was and got == was:
                report.add(app, path, scenario, "L7",
                           f"{name} 未提供，仍留着模板样图 {got}")
            elif got and was is None:
                report.add(app, path, scenario, "L7",
                           f"{name} 未提供，却被写成 {got}")


def _prompt_text(entries: dict, wf: dict) -> str:
    entry = entries.get("prompt") or {}
    value = _at((wf.get(str(entry.get("node"))) or {}).get("inputs") or {},
                str(entry.get("input") or ""))
    return value if isinstance(value, str) else ""


def _check_prompt_style(style: str, text: str, report: Report, app: str, path: str,
                        scenario: str) -> None:
    if style == "image" and "<Picture" in text:
        report.add(app, path, scenario, "L8", f"Qwen 系模板仍是 H3 写法：{text[:50]}")


# ------------------------------------------------------------------ 造数据

def _make_media(refs: dict[str, list[str]]) -> None:
    dirs = [Path(folder) for folder in config.comfy_media_dirs("input")]
    if not dirs:
        return
    dirs[0].mkdir(parents=True, exist_ok=True)
    for names in refs.values():
        for name in names:
            path = dirs[0] / name
            if not path.exists():
                path.write_bytes(b"wftest")


def _scenarios(entries: dict) -> list[dict[str, int]]:
    limits = {bucket: len(_slot_rows(entries, bucket)) for bucket in BUCKETS}
    primary = "images" if limits["images"] else ("audios" if limits["audios"] else "")
    if not primary:
        return [{"images": 0, "videos": 0, "audios": 0}]
    top = limits[primary]
    combos: list[dict[str, int]] = []
    for count in sorted({0, 1, 2, top}):
        if count > top:
            continue
        combo = {bucket: 0 for bucket in BUCKETS}
        combo[primary] = count
        combos.append(combo)
        if primary == "images":
            if limits["audios"]:
                extra = dict(combo)
                extra["audios"] = min(1, limits["audios"])
                combos.append(extra)
            if limits["videos"] and combo["images"]:
                extra = dict(combo)
                extra["videos"] = min(1, limits["videos"])
                combos.append(extra)
    uniq: list[dict[str, int]] = []
    for combo in combos:
        if combo not in uniq:
            uniq.append(combo)
    return uniq


def _refs_for(entries: dict, combo: dict[str, int]) -> dict[str, list[str]]:
    refs: dict[str, list[str]] = {}
    for bucket, count in combo.items():
        if count <= 0:
            continue
        kind = KIND_OF_BUCKET[bucket]
        refs[bucket] = [f"wftest_{kind}_{i + 1}{SUFFIX[kind]}" for i in range(count)]
    return refs


_SLOT_EXT = ((".file", ".mp4"), (".audio", ".wav"), (".image", ".png"))


def _dedicated_names(row: dict, entries: dict) -> set[str]:
    """哪些变量走专用 ref 桶（接续源这类）：按「节点.输入」对上契约里的 slot。"""
    slots = {str(spec.get("slot") or "")
             for name, spec in ((row.get("request") or {}).get("refs") or {}).items()
             if name not in BUCKETS and isinstance(spec, dict)}
    return {name for name, entry in entries.items()
            if f'{entry.get("node")}.{entry.get("input")}' in slots}


def _extra_refs(row: dict, entries: dict) -> dict[str, list | str]:
    """声明了、但不属于 images/videos/audios 的素材桶（目前只有接续源 `context`）。

    这些桶走「专用通道」：画布由 `h3-anchor-source.js` 单独递文件名，矩阵不补就等于
    每次都缺必填 —— 15 个场景全部停在「缺少必填素材」，接续/口播两条链路一次都
    没真正组装过。按 slot 后缀造一个同名假文件，让正向路径也过一遍。

    两个通道的键不一样，必须都发：
      * compose（`resource_spec`）认桶名 `context` → 写进 `900.file`；
      * narrow（`gen_api`）认变量名 `context_video` → 直接当 vars 用。
        画布前端发的是后者（`canvas-model-menu.js` 的 `out.context_video`）。
    """
    out: dict[str, list | str] = {}
    vars_of = {f'{entry.get("node")}.{entry.get("input")}': name
               for name, entry in entries.items()}
    for name, spec in ((row.get("request") or {}).get("refs") or {}).items():
        if name in BUCKETS or not isinstance(spec, dict):
            continue
        slot = str(spec.get("slot") or "")
        ext = next((suffix for tail, suffix in _SLOT_EXT if slot.endswith(tail)), ".mp4")
        fname = f"wftest_{name}_1{ext}"
        out[name] = [fname]
        var = vars_of.get(slot)
        if var and var not in BUCKETS:
            out[var] = fname
    return out


def _named_refs(entries: dict, combo: dict[str, int]) -> dict[str, list]:
    """带槽名的 refs，**故意逆序**。

    画布前端多图补齐发的是 `{slot, url}`（窄通道一直认这个格式）。compose 以前
    直接 `str(item)`，字典被当文件名写进 LoadImage；顺序也照 Upstream 连线而非契约。
    逆序发一遍，解包和认槽名这两件事任一没做对都会立刻错位。
    """
    out: dict[str, list] = {}
    for bucket, count in combo.items():
        if count <= 0:
            continue
        kind = KIND_OF_BUCKET[bucket]
        flat = [f"wftest_{kind}_{i + 1}{SUFFIX[kind]}" for i in range(count)]
        rows = [name for name, _entry in _slot_rows(entries, bucket)]
        items: list = [{"slot": rows[i], "url": fname}
                       for i, fname in enumerate(flat) if i < len(rows)]
        items += flat[len(items):]      # 契约槽位不够时，多出来的按裸文件名给
        out[bucket] = list(reversed(items))
    return out


def _expected_from(entries: dict, refs: dict[str, list]) -> dict[str, list[str]]:
    """带槽名的 refs → 按契约顺序排好的纯文件名（`_check_slots` 要的就是这个）。"""
    exp: dict[str, list[str]] = {}
    for bucket, items in refs.items():
        got: dict[str, str] = {}
        spare: list[str] = []
        for item in items:
            if isinstance(item, dict):
                got[str(item.get("slot") or "")] = str(item.get("url") or "")
            elif item:
                spare.append(str(item))
        exp[bucket] = [got[name] for name, _entry in _slot_rows(entries, bucket)
                       if got.get(name)] + spare
    return exp


def _values_for(row: dict, entries: dict, refs: dict[str, list[str]], prompt: str,
                template: Optional[dict] = None) -> dict[str, Any]:
    """画布会递上来的值：prompt/seed/素材 + 其余必填参数。

    必填参数直接沿用**模板当前值**——模板本来就能跑，拿它自己的值最不容易把
    测试变成「参数没兜住」的噪声；我们要验的是素材与提示词，不是参数面板。

    prompt / seed 只在契约里真有这两个变量时才递：超分这类工具模板根本不接
    提示词，硬塞会被 `gen_api` 明确拒掉（「契约里没有提示词槽」），
    那不是缺陷，是我们把「生成模板」的假设套到了「工具」上。
    """
    values: dict[str, Any] = {}
    if "prompt" in entries:
        values["prompt"] = prompt
    if "seed" in entries:
        values["seed"] = 20261121
    if refs.get("images"):
        values["source"] = refs["images"][0]
    spec = resource_spec._request_params(row)
    for name, item in spec.items():
        if name in values:
            continue
        if isinstance(item, str):
            at = item
            if "const" in item:
                continue
        elif isinstance(item, dict):
            if "const" in item or item.get("default") is not None:
                continue
            at = str(item.get("at") or "")
        else:
            continue
        node_id, _, field = at.partition(".")
        if template and node_id and field:
            current = _at((template.get(node_id) or {}).get("inputs") or {}, field)
            if current is not MISSING and not isinstance(current, (list, dict)):
                values[name] = current
                continue
        defn = (entries.get(name) or {}).get("def") or {}
        if defn.get("default") is not None:
            values[name] = defn["default"]
        elif defn.get("options"):
            values[name] = defn["options"][0]
    # 契约里 required、但画布用专门控件递进来的素材变量（接续源视频）
    for name, entry in entries.items():
        if not entry.get("required") or name in values:
            continue
        bucket = _bucket_of(name, entry)
        if bucket:
            values[name] = f"wftest_required_{name}{SUFFIX[KIND_OF_BUCKET[bucket]]}"
    return values


# ------------------------------------------------------------------ 主流程

def run_app(app: dict, report: Report, verbose: bool) -> None:
    workflow = str(app["workflow"])
    row, _matched = resource_spec.lookup_tool(workflow)
    if not row:
        report.add(app["id"], "compose", "-", "X0", f"目录里找不到 {workflow}")
        return
    entries = resource_spec.workflow_spec.load(workflow).get("entries") or {}
    _DEDICATED.clear()
    _DEDICATED.update(_dedicated_names(row, entries))
    template = workflows.load(workflow)
    info = comfy.object_info()
    model = gen_catalog.model(app["id"]) or {}
    style = str(model.get("prompt_ref_style") or "")
    needs_source = bool((resource_spec._request_params(row) or {}).get("source"))

    for combo in _scenarios(entries):
        if needs_source and not combo.get("images"):
            continue      # 编辑类模板没有底图本来就该报错，不算组装缺陷
        refs = _refs_for(entries, combo)
        refs.update(_extra_refs(row, entries))
        _make_media(refs)
        label = "+".join(f"{k}:{v}" for k, v in combo.items() if v) or "无素材"
        prompt = (" ".join(f"<Picture {i + 1}>" for i in range(combo["images"]))
                  or "测试提示词")
        values = _values_for(row, entries, refs, prompt, template)
        _make_media({"x": [v for v in values.values()
                           if isinstance(v, str) and v.startswith("wftest_")]})
        if verbose:
            print(f"  · {label}")

        # ---- compose 通道 ----
        try:
            plan = resource_spec.build_request(app["kind"], workflow,
                                               values=values, refs=refs)
            if plan.get("missing"):
                report.add(app["id"], "compose", label, "X1",
                           f"必填值没兜住：{plan['missing']}")
            else:
                req = dict(plan.get("body") or {})
                req["workflow"] = workflow
                wf, _meta = workflows.build_workflow(req)
                _validate(wf, template, info, report, app["id"], "compose", label)
                _check_slots(wf, template, entries, refs, report, app["id"], "compose", label,
                             skip=set(values))
                _check_prompt_style(style, _prompt_text(entries, wf), report, app["id"],
                                    "compose", label)
        except Exception as exc:  # noqa: BLE001 - 组装失败本身就是结论
            code = "R1" if "缺少必填" in str(exc) else "X2"
            report.add(app["id"], "compose", label, code, f"{type(exc).__name__}: {exc}")

        # ---- compose 通道·带槽名且逆序（前端多图补齐发的就是这个形状）----
        named = _named_refs(entries, combo)
        named.update(_extra_refs(row, entries))   # 接续源走专用通道，漏了就是每次缺必填
        if named:
            try:
                plan2 = resource_spec.build_request(app["kind"], workflow,
                                                    values=values, refs=named)
                if not plan2.get("missing"):
                    raw = json.dumps(plan2.get("body") or {}, ensure_ascii=False)
                    if "{'slot'" in raw or '{"slot"' in raw:
                        # 组装层没解包：这份 params 会被原样提交，LoadImage 拿到的是
                        # 字典字面量，ComfyUI 只会报 Invalid image file。
                        report.add(app["id"], "compose#named", label, "L9",
                                   "带槽名的条目被 str() 成了文件名")
                    req2 = dict(plan2.get("body") or {})
                    req2["workflow"] = workflow
                    wf2, _meta = workflows.build_workflow(req2)
                    _validate(wf2, template, info, report, app["id"], "compose#named", label)
                    _check_slots(wf2, template, entries, _expected_from(entries, named),
                                 report, app["id"], "compose#named", label, skip=set(values))
            except Exception as exc:  # noqa: BLE001
                code = "R1" if "缺少必填" in str(exc) else "X2"
                report.add(app["id"], "compose#named", label, code,
                           f"{type(exc).__name__}: {exc}")

        # ---- narrow 通道（画布接了模型时走这条）----
        if not any(_slot_rows(entries, b) for b in BUCKETS):
            continue
        try:
            payload = {
                "model_id": app["id"], "params": {},
                "vars": {k: v for k, v in values.items()
                         if k not in ("prompt", "source") and isinstance(v, str)
                         and k in entries},
                "refs": refs,
                "snapshot": {"canvas_id": "wftest", "node_id": "n1", "label": "matrix",
                             "seed": 20261121},
            }
            # 同上：契约里没有提示词槽就不递，工具模板（超分）只吃素材
            if "prompt" in entries:
                payload["prompt"] = prompt
            req = gen_api._local_request(model, payload)
            wf, _meta = workflows.build_workflow(req)
            _validate(wf, template, info, report, app["id"], "narrow", label)
            _check_slots(wf, template, entries, refs, report, app["id"], "narrow", label,
                         skip=set(values))
            _check_prompt_style(style, _prompt_text(entries, wf), report, app["id"],
                                "narrow", label)
        except Exception as exc:  # noqa: BLE001
            code = "R1" if "缺少必填" in str(exc) else "X2"
            report.add(app["id"], "narrow", label, code, f"{type(exc).__name__}: {exc}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--app", action="append", default=[], help="只测某个应用 id（可重复）")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--code", action="append", default=[], help="只打印某类问题码")
    args = ap.parse_args()

    apps = _apps()
    if args.app:
        apps = [a for a in apps if a["id"] in args.app]
    report = Report()
    for app in apps:
        before = len(report.rows)
        run_app(app, report, args.verbose)
        added = report.rows[before:]
        # R1 = 「缺必填素材 → 明确报错」是期望行为，不算失败；否则语音克隆/打样类模板
        # 每跑一次都会挂红，真出问题时反而看不出来。
        bad = [row for row in added if row["code"] != "R1"]
        exp = len(added) - len(bad)
        tail = f"，{exp} 条缺必填报错（预期）" if exp else ""
        print(f"{'OK  ' if not bad else 'FAIL'} {app['id']}（{len(bad)} 项{tail}）")
    print()
    rows = [row for row in report.rows if row["code"] != "R1"]
    if args.code:
        rows = [row for row in rows if row["code"] in args.code]
    for row in rows:
        print(f"[{row['code']}] {row['app']} · {row['path']} · {row['scenario']} :: {row['detail']}")
    expected = [row for row in report.rows if row["code"] == "R1"]
    real = [row for row in report.rows if row["code"] != "R1"]
    if real:
        print()
        print("按类型计数：", json.dumps(report.codes(), ensure_ascii=False))
        return 1
    print(f"{len(apps)} 个模板全过（{len(expected)} 条「缺必填 → 明确报错」属预期）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
