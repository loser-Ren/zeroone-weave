# -*- coding: utf-8 -*-
# hardcode-audit: data-layer —— 协议/分类/变量表本身是数据，审计跳过
"""导入 ComfyUI 工作流，注册成目录里的一个模型（`/api/gen/tasks` 直接按 model_id 调）。

分工：结构转换在 `workflow_ui`，参数分类在 `workflow_probe`，契约落盘在 `workflow_build`；
这里只负责三件"导入必须有、别处不该管"的事：

  1. 命名与落盘：`workflows/imported/<slug>.json` + 同名 `.config.json`（原子写）。
  2. 目录登记：`data/gen_catalog.json` 里加一条 comfy-local 模型，参数/素材槽从契约派生，
     前端照声明渲染，不用再改代码。
  3. 幂等与撤下：同 id 重导默认拒绝（要覆盖得显式 `overwrite`）；撤下只摘目录登记，
     工作流文件保留（用户的模板不能被一个接口请求删掉）。

工作流文件按**原样**保存（模型文件名里的占位符不展开）：`workflows.load` 与契约加载都会
走 `workflow_models.localize`，这样同一份导入在别的机器上换个 `.env` 就能跑。
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import uuid
from typing import Any, Optional

from . import (comfy, config, gen_catalog, workflow_build, workflow_custom, workflow_models,
               workflow_probe, workflow_spec, workflow_ui, workflow_vars)

IMPORT_DIR = config.WORKFLOW_DIR / "imported"
TRASH_DIR = IMPORT_DIR / ".trash"
MODEL_PREFIX = "custom/"
SLUG_RE = re.compile(r"[^a-zA-Z0-9_\-\u4e00-\u9fa5]+")
MAX_SLUG = 40
MAX_BYTES = 8 * 1024 * 1024
MODEL_EXTS = (".safetensors", ".pth", ".ckpt", ".pt", ".bin", ".gguf", ".onnx")
OUT_KIND = {"image": ("image", "image"), "video": ("video-generic", "video"),
            "audio": ("audio", "audio")}
MEDIA_TYPE = {"image": "images", "video": "videos", "audio": "audios"}
VAR_PREFIX = {"images": "ref_image_", "videos": "ref_video_", "audios": "ref_audio_"}
SINGLE_VARS = {
    "images": ("input_image", "first_frame", "last_frame"),
    "videos": ("source_video", "context_video"),
    "audios": ("source_audio", "drive_audio"),
}


class ImportFailure(ValueError):
    """导入请求不合法（格式、命名、重复、超限）。路由层统一转 400。"""


# ---------------------------------------------------------------- 读入与转换

def parse_document(data: Any) -> tuple[dict, list[str]]:
    """任意工作流 JSON → (API 节点图, 转换提示)。兼容 UI 格式与 API 格式。

    两条路都要过控件体检：UI 格式在 `to_api` 里按控件声明查，API 格式已经是
    节点图（`is_api_format` 直接放行），只能靠 `check_api_widgets` 按值类型查
    —— 漏掉后者就是 `moss--api.json` 那次错位一路走到 ComfyUI 才报错的成因。
    """
    try:
        if workflow_probe.is_api_format(data):
            workflow_ui.check_api_widgets(data)
            return data, []
        return workflow_ui.to_api(data)
    except workflow_ui.UIError as exc:
        raise ImportFailure(str(exc)) from exc


def read_bytes(payload: bytes) -> dict:
    if len(payload) > MAX_BYTES:
        raise ImportFailure(f"工作流文件超过 {MAX_BYTES // 1024 // 1024} MB")
    try:
        data = json.loads(payload.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ImportFailure(f"不是合法的 JSON：{exc}") from exc
    if not isinstance(data, dict) or not data:
        raise ImportFailure("工作流内容为空")
    return data


# ---------------------------------------------------------------- 契约与目录条目

def slug_of(name: str) -> str:
    """文件名用的 slug：允许中文，用户能看懂是哪个模板。"""
    text = SLUG_RE.sub("-", str(name or "").strip()).strip("-.")
    return (text[:MAX_SLUG] or f"wf-{uuid.uuid4().hex[:8]}").strip("-.")


def ascii_slug(name: str) -> str:
    """模型 id 用的 slug：只留 ASCII。

    id 会出现在 URL、curl、终端里，中文 id 到处要转义；标题照样可以是中文（label 用它）。
    """
    text = re.sub(r"[^a-z0-9_-]+", "-", str(name or "").strip().lower()).strip("-")
    return (text[:MAX_SLUG] or f"wf-{uuid.uuid4().hex[:8]}").strip("-")


def _param_decl(entry: dict) -> Optional[dict]:
    defn = entry["def"]
    kind = str(defn.get("type") or "text")
    if kind in ("image", "video", "audio"):
        return None
    decl = {
        "label": defn.get("label") or entry["name"],
        "type": ("select" if kind == "enum" else
                 "switch" if kind == "bool" else
                 "number" if kind in ("int", "float", "number") else "text"),
    }
    for key in ("default", "min", "max", "step"):
        if defn.get(key) is not None:
            decl[key] = defn[key]
    if kind == "enum":
        decl["options"] = list(defn.get("options") or [])
    if defn.get("note"):
        decl["hint"] = defn["note"]
    return decl


def parameter_decls(contract: dict) -> dict[str, dict]:
    """契约 → 前端参数下拉用的声明（素材槽不进 params，进 inputs）。

    `ui.labels` / `ui.defaults` 是导入时「参数映射」写下的用户覆盖（按
    `节点.输入` 索引）：标准变量的 label 来自变量表、改不动，所以把用户起的
    中文名放在展示层，这里统一覆盖，画布 / 应用页 / 设计器才不会各叫各的。
    """
    table = workflow_vars.workflow_vars()
    ui = contract.get("ui") or {}
    labels = ui.get("labels") or {}
    defaults = ui.get("defaults") or {}
    # 同名参数消歧用的素材名：节点 → lora_name（同一预设落到两个 LoRA 节点时，
    # 两个都叫「LoRA 强度」没法用，用各自挂的 LoRA 文件名区分）。
    lora_names = {str(item.get("node")): str(item.get("value") or "")
                  for item in contract.get("locked") or []
                  if str(item.get("input") or "") == "lora_name"}
    rows: list[tuple[str, dict, Any]] = []
    for item in contract.get("standard") or []:
        defn = dict(table.get(item["var"]) or {})
        # 契约里带模板原值（导入反推写入）就用它：表单预填的是这份模板的真实默认，
        # 不是变量表里那一份通用默认——两者经常不一样（比如像素 1.0 vs 0.7）。
        if item.get("kind") != "slot" and item.get("default") is not None:
            defn["default"] = item["default"]
        fid = f"{item.get('node')}.{item.get('input')}"
        if labels.get(fid):
            defn["label"] = str(labels[fid])[:40]
        if defaults.get(fid) is not None:
            defn["default"] = defaults[fid]
        rows.append((item["var"], {"name": item["var"], "def": defn}, item.get("node")))
    for item in contract.get("custom") or []:
        fid = f"{item.get('node')}.{item.get('input')}"
        decl_src = dict(item)
        if labels.get(fid):
            decl_src["label"] = str(labels[fid])[:40]
        if defaults.get(fid) is not None:
            decl_src["default"] = defaults[fid]
        rows.append((item["id"], {"name": item["id"], "def": decl_src}, item.get("node")))
    out: dict[str, dict] = {}
    for name, entry, _node in rows:
        decl = _param_decl(entry)
        if decl:
            out[name] = decl
    _disambiguate_labels(out, rows, lora_names)
    return out


def _disambiguate_labels(out: dict[str, dict], rows: list, lora_names: dict) -> None:
    """同名参数并列时加后缀：优先用节点挂的 LoRA 文件名，否则用节点号。"""
    counts: dict[str, int] = {}
    for decl in out.values():
        counts[decl["label"]] = counts.get(decl["label"], 0) + 1
    for name, _entry, node in rows:
        decl = out.get(name)
        if not decl:
            continue
        label = decl["label"]
        if counts.get(label, 0) < 2:
            continue
        raw = lora_names.get(str(node or ""), "")
        stem = re.sub(r"\.(safetensors|pth|ckpt|pt|bin|gguf|onnx)$", "", raw, flags=re.I)
        stem = stem.replace("\\", "/").split("/")[-1] if stem else ""
        suffix = stem or f"节点 {node}" if node else name
        if suffix:
            decl["label"] = f"{label} · {suffix}"


def media_slots(contract: dict) -> dict[str, dict]:
    """契约 → 素材槽声明：能收几条 + 每条的真实槽名。

    槽名必须来自契约（input_image / ref_image_1…），不能猜——应用页表单按这个名字
    提交 refs，猜错一个字后端就会 400。**顺序 = standard 的声明顺序**，与
    `workflow_spec.slot_order` / 窄接口落槽完全同源：第 1 张素材必须对应
    `<Picture 1>`。以前写成「编号槽在前、语义槽补位」，qwen 编辑的目录就声明成
    [ref_image_2, ref_image_3, input_image]，前端按它映射，P1 直接落进 ref_image_2。
    """
    out: dict[str, dict] = {}
    for bucket, prefix in VAR_PREFIX.items():
        slots: list[str] = []
        for item in contract.get("standard") or []:
            var = str(item.get("var") or "")
            if not var:
                continue
            if (var.startswith(prefix) and var[len(prefix):].isdigit()) \
                    or var in SINGLE_VARS[bucket]:
                slots.append(var)
        if slots:
            out[bucket] = {"label": {"images": "参考图", "videos": "参考视频",
                                     "audios": "参考音频"}[bucket],
                           "max": len(slots),
                           "accept": bucket[:-1],
                           "slots": slots}
    return out


# 画布 values 的键 → 契约里可能叫什么（顺序即优先级）。
# 画布只递这几个语义名，落到哪个节点由契约决定 —— 统一从这里过一遍，
# 就不会出现「画布传 duration、模板叫 duration_seconds」这种静默丢参数。
# megapixels 也在内：mj-krea 这类模板的尺寸全靠「比例 + 百万像素」两个变量表达
# （节点里没有裸的 width/height），漏了它 writes 就不含清晰度，画布参数条
# 会把「清晰度由模板固定」摆出来——而模板明明开放了这个变量。
CANVAS_INPUT_ALIASES: dict[str, tuple[str, ...]] = {
    "prompt": ("prompt",),
    "seed": ("seed",),
    "width": ("width",),
    "height": ("height",),
    "aspect_ratio": ("aspect_ratio",),
    "megapixels": ("megapixels",),
    "duration": ("duration_seconds", "duration"),
    # 画布「张数」是标准面，不认模板里 c_batch_size 这种自定义名。契约只要
    # 声明了 batch_size 标准变量，这里就把它翻译成 request.params.batch_size。
    "batch_size": ("batch_size",),
}

REF_LOADERS = {
    "images": {"class_type": "LoadImage", "input": "image", "title": "参考图 {n}", "offset": 0},
    "videos": {"class_type": "LoadVideo", "input": "file", "title": "参考视频 {n}", "offset": 20},
    "audios": {"class_type": "LoadAudio", "input": "audio", "title": "参考音频 {n}", "offset": 40},
}


def _max_node_id(workflow: dict) -> int:
    """工作流里最大的数字节点号：新加载节点从它后面排，别撞上模板自己的节点。"""
    ids = [int(str(key)) for key in (workflow or {}) if str(key).isdigit()]
    return max(ids) if ids else 0


def _indexed_slots(rows: list[str]) -> bool:
    """这些槽能不能用「同节点 + 字段 {i}」一个模板表达。

    条件：同一个节点、字段去掉尾部数字后完全一致、且尾部数字正好是 0..n-1。
    只满足前两条也不够 —— 模板里只留 ref_image_0 和 ref_image_3 时，{i} 会写进
    0/1 两个位置，第二张图落错槽。
    """
    if not rows:
        return False
    nodes = {row.partition(".")[0] for row in rows}
    if len(nodes) != 1:
        return False
    fields, indices = set(), []
    for row in rows:
        node, _, field = row.partition(".")
        hit = re.search(r"(\d+)$", field)
        if not hit or hit.start() == 0:
            return False
        fields.add(field[: hit.start()])
        indices.append(int(hit.group(1)))
    if len(fields) != 1:
        return False
    return sorted(indices) == list(range(len(rows)))


def request_of(contract: dict, workflow: dict) -> dict:
    """契约 → 画布执行用的 request 声明（参数落点 + 参考槽）。

    这是「上传什么就能跑什么」的关键一步：以前只有内置模板带 request，上传的
    工作流只能走通用通道，画布的执行链（都走 /resources/compose）拿不到落点。
    契约里 `standard` 已经写明每个变量落在哪个节点的哪个输入，这里只是换个形状。
    """
    standard = contract.get("standard") or []
    by_var: dict[str, str] = {}
    params: dict[str, object] = {}
    slot_rows: dict[str, list[str]] = {"images": [], "videos": [], "audios": []}
    ref_prefix = {"images": "ref_image", "videos": "ref_video", "audios": "ref_audio"}
    # 语义单槽（source_audio / drive_audio）：输入名本身不带下标（`136.drive_audio`），
    # 套不了 ref_image_{i} 那套模板，要记住变量对应的字面落点
    single_slot: dict[str, str] = {}
    for item in standard:
        var = str(item.get("var") or "")
        node = str(item.get("node") or "")
        inp = str(item.get("input") or "")
        if not var or not node or not inp:
            continue
        if str(item.get("kind") or "") == "slot":
            for bucket, prefix in ref_prefix.items():
                if var.startswith(prefix):
                    slot_rows[bucket].append(f"{node}.{inp}")
                    break
            else:
                # 语义单槽：编辑类模板的底图落点是画布约定的 source；
                # 首帧 / 尾帧各进一个参考图槽。其余单槽暂无取值通道，先不映射。
                if var in SINGLE_VARS["images"]:
                    if var == "input_image":
                        params["source"] = f"{node}.{inp}"
                    # 底图同时也是第 1 个素材槽：不并进 slot_rows 的话，
                    # 后面 2..N 张的序号会整体前移一位（P2 落进 P1 的槽）。
                    # first_frame / last_frame 同理必须都进：只认首帧的话，
                    # 首尾帧模板的第二张图永远接不上（WF-08 实测）。
                    slot_rows["images"].append(f"{node}.{inp}")
                elif var in SINGLE_VARS["audios"]:
                    # 口型/配音模板的音频槽：drive_audio 直接喂音频条件节点，
                    # 不再多一层 ref_audios 列表。丢掉这一条，模板里写死的
                    # audio_mode=lock_source 就没有源音，ComfyUI 只会回一句
                    # `Audio mode lock_source requires drive_audio`。
                    slot_rows["audios"].append(f"{node}.{inp}")
                    single_slot[var] = f"{node}.{inp}"
            continue
        by_var[var] = f"{node}.{inp}"

    for canvas_key, names in CANVAS_INPUT_ALIASES.items():
        for name in names:
            if name in by_var:
                # 张数缺省 1：外部调用 / 老前端不递 batch_size 时不能再报缺参，
                # 否则给工作流加一个标准变量就把别的入口全挡在门外。
                params[canvas_key] = ({"at": by_var[name], "default": 1}
                                      if canvas_key == "batch_size" else by_var[name])
                break
    # 契约自定义参数（c_ 前缀）：画布节点里填过的 customParams 用同名键递进来；
    # 没填就吃契约里的默认值（写进声明，别让缺省值变成「缺少参数」挡住执行）
    for item in contract.get("custom") or []:
        name = str(item.get("id") or "")
        node, inp = str(item.get("node") or ""), str(item.get("input") or "")
        if not (name and node and inp):
            continue
        at = f"{node}.{inp}"
        if item.get("default") is not None:
            params[name] = {"at": at, "default": item["default"]}
        else:
            params[name] = at

    base = _max_node_id(workflow) + 10
    refs: dict[str, dict] = {}
    for bucket, rows in slot_rows.items():
        if not rows:
            continue
        loader = dict(REF_LOADERS[bucket])
        offset = int(loader.pop("offset"))
        loader["id_base"] = base + offset
        spec = {"max": len(rows), "loader": loader}
        if _indexed_slots(rows):
            # 同节点同字段、后缀正好是 0..n-1（H3 的 ref_image_0..8）：一个 {i} 模板够用
            node, _, field = rows[0].partition(".")
            field = re.sub(r"\d+$", "{i}", field)
            spec["slot"] = node + "." + field
        else:
            # 槽位分散在不同节点（qwen 编辑 425/431/447）或同节点不同字段
            # （首尾帧 136.first_frame / 136.last_frame）：{i} 模板会把第 2 张素材
            # 写回第 1 个槽，最后一张覆盖前面所有 —— 必须逐条写明白落点。
            spec["slots"] = list(rows)
            spec["slot"] = rows[0]
        if bucket == "audios" and single_slot.get("drive_audio"):
            # 第 0 条音频进 drive_audio 而不是 ref_audios：这是口型模板的事实
            # （与 gen_catalog 里 lipsync 条目的声明同义），不是画布的分支
            spec["drive"] = {"index": 0, "slot": single_slot["drive_audio"],
                             "title": "源音频 drive_audio"}
        if bucket == "videos":
            # 参考视频要先拆帧再进槽：拆帧节点紧跟加载节点编号
            spec["via"] = {"class_type": "GetVideoComponents", "input": "video",
                           "id_base": base + offset + 10, "title": "参考视频帧 {n}"}
        refs[bucket] = spec

    out: dict = {"type": "comfy", "params": params}
    if refs:
        out["refs"] = refs
        out["clear_refs"] = list(refs)
    # 契约可带 base_lora（基座/LoRA 落点声明）：上传的模板想支持「换基座挂 LoRA」
    # 就写这份，形状与内置模板一致（unet/clip/lora/samplers/match）。
    base_lora = contract.get("base_lora")
    if isinstance(base_lora, dict) and base_lora:
        out["base_lora"] = dict(base_lora)
        out["ops"] = ["base_lora"]
    return out


def catalog_entry(model_id: str, slug: str, title: str, contract: dict,
                  workflow: Optional[dict] = None) -> dict:
    primary = (contract.get("outputs") or {}).get("primary") or {}
    kind, mode = OUT_KIND.get(str(primary.get("kind") or ""), ("image", "image"))
    entry = {
        "id": model_id,
        "provider": "comfy-local",
        "kind": kind,
        "label": title,
        "note": "导入的 ComfyUI 工作流（参数由契约自动反推）",
        "workflow": f"imported/{slug}.json",
        "contract": f"imported/{slug}.config.json",
        "mode": mode,
        "params": parameter_decls(contract),
        "inputs": media_slots(contract),
        "capabilities": {"imported": True},
        "pinned": {"rev": time.strftime("%Y-%m-%d"), "source": "imported"},
    }
    if isinstance(workflow, dict) and workflow:
        # 有工作流才能算出加载节点编号；没有就留空，执行时如实报「组装不出」
        entry["request"] = request_of(contract, workflow)
    return entry


def _sanitize_custom(contract: dict, notes: list[str]) -> None:
    """把反推出来但不合规的 custom 条目降级成 locked。

    反推是猜的：拿不到预设的字段、绑了同名预设的第二个节点、label 与预设打架，
    都可能出来一条过不了 `workflow_custom.validate` 的条目。整份契约因为一条参数
    报废是最差的体验（页面只会看到一个 500），所以逐条校验、不合规的就地降级为
    「保持模板原值」，并把这句原因写进 notes 和 locked.reason。
    """
    keep: list[dict] = []
    taken = {(str(item.get("node")), str(item.get("input")))
             for item in contract.get("locked") or []}
    for item in contract.get("custom") or []:
        name = str(item.get("id") or "")
        try:
            workflow_custom.validate(name, item)
        except workflow_vars.SpecError as exc:
            key = (str(item.get("node") or ""), str(item.get("input") or ""))
            if key not in taken:
                taken.add(key)
                contract.setdefault("locked", []).append({
                    "node": key[0], "input": key[1], "value": item.get("default"),
                    "reason": f"参数 {name} 不合规（{exc}），保持模板原值",
                })
            notes.append(f"参数 {name} 无法作为可调项（{exc}），已改为固定模板原值")
        else:
            keep.append(item)
    contract["custom"] = keep


def _strip_slot_defaults(contract: dict, notes: list[str]) -> None:
    """素材槽不带源工作流的本地文件名默认值。

    `ref_image_1` / `ref_audio_1` 这类 kind=slot 的条目，反推时会把工作流里
    写死的 LoadImage / LoadAudio 文件名（如 ggmv_identity.png）当成默认值写进契约。
    那份文件属于原作者的工作目录，新用户既没有也不该被提示去填；槽位本就该由
    应用页的上传区在运行时提供。留着它只会让应用页参数列表多出一个假必填项。
    """
    cleared = 0
    for item in contract.get("standard") or []:
        if not isinstance(item, dict) or str(item.get("kind") or "") != "slot":
            continue
        if item.get("default") not in (None, ""):
            item.pop("default", None)
            cleared += 1
    if cleared:
        notes.append(f"已清掉 {cleared} 个参考素材槽的模板默认文件名（由应用页上传区提供）")


def build_contract(workflow: dict, slug: str, title: str, profile: str = "") -> tuple[dict, list[str]]:
    """反推契约（不写盘）。notes 里是分类过程中的解释，直接回给调用方。"""
    workflow_build.take_notes()
    contract = workflow_build.build_config(
        workflow, title=title, name=f"imported/{slug}.json",
        profile_name=profile or None,
    )
    notes = workflow_build.take_notes()
    _sanitize_custom(contract, notes)
    _strip_slot_defaults(contract, notes)
    if not contract.get("standard") and not contract.get("custom"):
        raise ImportFailure("这个工作流没有可暴露的参数（提示词/尺寸都没有），无法作为模型调用")
    if not (contract.get("outputs") or {}).get("primary"):
        notes.append("没找到 SaveImage / SaveVideo / SaveAudio 输出节点：产物可能落不到 assets/output")
    # 落盘前先按真实契约解析一遍：反推的条目可能还有 locked 与 standard 撞车这类
    # 结构问题，这里挡住比等用户点开模型再 500 好查得多。
    try:
        workflow_spec.parse(contract)
    except workflow_vars.SpecError as exc:
        raise ImportFailure(f"反推出来的契约不成立：{exc}。可在专家模式里手改契约后再导入") from exc
    return contract, notes


def _safe_report(config: dict) -> str:
    """汇报文字只是给人看的；自定义契约缺一两个可选字段也不该把导入打成 500。"""
    try:
        return workflow_build.report(config)
    except (KeyError, TypeError, ValueError) as exc:
        return f"（契约摘要生成失败：{exc}；不影响导入）"


def _orphan_bindings(workflow: dict, contract: dict) -> list[str]:
    """提示词接到了「没人引用的节点」上：用户写什么都不会生效，而且不报错。

    真实事故（mj-krea 导入模板）：`prompt` 变到节点 1064（一个孤立的 CR Prompt Text），
    真正的正向提示词在 1073 且被写进 `locked`，于是不管输入什么，出来的都是模板里那句
    "帽檐下的休憩 / 咖啡店女孩"。这类问题在跑之前完全看不出来，所以导入时就要说。
    """
    refs: set[str] = set()
    for node in (workflow or {}).values():
        for value in ((node or {}).get("inputs") or {}).values():
            if isinstance(value, list) and len(value) == 2 and str(value[0]) in workflow:
                refs.add(str(value[0]))
    found: list[str] = []
    layers = ("standard", "custom")
    for layer in layers:
        for item in contract.get(layer) or []:
            name = str(item.get("var") or item.get("id") or "")
            if name not in ("prompt", "negative_prompt"):
                continue
            node = str(item.get("node") or "")
            if node and node not in refs and len(workflow) > 1:
                found.append(f"{name} 接在节点 {node} 上，但没有任何节点引用它")
    return found


def _model_warnings(workflow: dict, contract: Optional[dict] = None) -> dict:
    """导入后能不能真跑：缺哪些权重、哪些占位符还没配。

    导入本身不拦（ComfyUI 可能没开、模型可能后装），但要把话说在前面——
    "导入成功，跑起来报 Value not in list"是最难查的一类问题。
    """
    unmapped = workflow_models.unresolved(workflow)
    orphans = _orphan_bindings(workflow, contract or {})
    localized = workflow_models.localize(workflow)
    missing: list[str] = []
    try:
        info = comfy.object_info()
    except Exception:  # noqa: BLE001 - 离线就不判断，只是少一条提示
        return {"unmapped": unmapped, "orphans": orphans, "missing": [],
                "missing_nodes": [], "checked": False}
    # 节点类缺失比模型缺失更致命：整张图根本提交不上去（ComfyUI 报 missing node type）。
    # 以前只比模型文件，用户导入一份依赖自定义节点的工作流，要等到点生成才知道。
    known = set(info.keys()) if isinstance(info, dict) else set()
    missing_nodes = sorted({
        str((node or {}).get("class_type") or "")
        for node in (localized or {}).values()
        if isinstance(node, dict) and str(node.get("class_type") or "") not in ("", "Reroute")
        and str(node.get("class_type") or "") not in known
    })
    for node_id, node in (localized or {}).items():
        klass = str((node or {}).get("class_type") or "")
        for name, value in ((node or {}).get("inputs") or {}).items():
            if not workflow_probe.is_model_file(value):
                continue
            try:
                options = comfy.input_options(klass, name)
            except Exception:  # noqa: BLE001
                continue
            # 只有"下拉里全是模型文件"的输入才值得比对：weight_dtype 这种枚举也接受
            # .safetensors 结尾的字符串，比对下去会把占位符误报成缺模型。
            if not any(workflow_probe.is_model_file(item) for item in options):
                continue
            if value not in options:
                missing.append(f"{node_id}.{name} = {value}")
    return {"unmapped": unmapped, "orphans": orphans, "missing": missing,
            "missing_nodes": missing_nodes, "checked": True}


def _existing(model_id: str, slug: str) -> dict:
    """预览时先说清「会撞上谁」，别让用户点了「接入」才拿到 400。

    两类冲突分开报：模型 id 已登记（覆盖会替换那张卡片）、工作流文件名已存在
    （同名 slug 会写到同一份 imported/<slug>.json）。
    """
    out = {"model_id": "", "label": "", "workflow_file": "",
           "model_conflict": False, "file_conflict": False, "conflict": False}
    try:
        rows = _catalog_read().get("models") or []
    except ImportFailure:
        rows = []
    for row in rows:
        if isinstance(row, dict) and str(row.get("id") or "") == model_id:
            out["model_id"] = model_id
            out["label"] = str(row.get("label") or "")
            out["model_conflict"] = True
            break
    if (IMPORT_DIR / f"{slug}.json").is_file():
        out["workflow_file"] = f"imported/{slug}.json"
        out["file_conflict"] = True
    out["conflict"] = bool(out["model_conflict"] or out["file_conflict"])
    return out


def preview(data: Any, title: str = "", profile: str = "") -> dict:
    """只探测不落盘：返回会写成什么样，给「导入前看一眼」。"""
    fmt = "api" if workflow_probe.is_api_format(data) else "ui"
    workflow, notes = parse_document(data)
    slug = slug_of(title or "preview")
    contract, more = build_contract(workflow, slug, title or slug, profile)
    model_id = MODEL_PREFIX + ascii_slug(title or slug)
    return {
        "format": fmt,
        "slug": slug,
        "model_id": model_id,
        "existing": _existing(model_id, slug),
        "nodes": len(workflow),
        "contract": {key: contract.get(key) for key in
                     ("spec_version", "title", "profile", "outputs", "custom_quota")},
        "params": parameter_decls(contract),
        "inputs": media_slots(contract),
        "locked": [{"node": item["node"], "input": item["input"]}
                   for item in contract.get("locked") or []],
        "models": _model_warnings(workflow, contract),
        "report": _safe_report(contract),
        "notes": notes + more,
    }


# ---------------------------------------------------------------- 落盘

def _replace_retry(tmp, path, tries: int = 5) -> None:
    """Windows 上 os.replace 会撞上「别人正打开着目标文件」的瞬时拒绝（WinError 5）。

    杀软在扫新写的 json、另一个进程正在读这个文件、编辑器开着，都会被算成「拒绝访问」，
    而且下一个 tick 就好了 —— 这跟「目录只读 / 没 ACL 权限」是两回事，但报错长得一样。
    所以只对 PermissionError 重试几次（最多约 1.5 秒），真没权限时照旧抛出去。
    不去吞别的 OSError：磁盘满、路径非法这些重试一百次也没用。
    """
    for attempt in range(1, tries + 1):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt >= tries:
                raise
            time.sleep(0.15 * attempt)


def _atomic_write(path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(text)
        _replace_retry(tmp, path)
    except OSError as exc:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise ImportFailure(f"写文件失败：{exc}") from exc


def _catalog_read() -> dict:
    path = config.GEN_CATALOG_FILE
    if not path.is_file():
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise ImportFailure(f"模型目录文件读不了：{exc}") from exc
    return data if isinstance(data, dict) else {}


def _catalog_write(models: list[dict]) -> None:
    data = _catalog_read()
    data["models"] = models
    _atomic_write(config.GEN_CATALOG_FILE, json.dumps(data, ensure_ascii=False, indent=2))


def imported_models() -> list[dict]:
    return [row for row in _catalog_read().get("models") or []
            if isinstance(row, dict) and str(row.get("id") or "").startswith(MODEL_PREFIX)]


def validate_contract(raw: Any, slug: str, title: str) -> dict:
    """专家模式允许自带契约（而不是自动反推）。校验走 workflow_spec.parse，
    写错一处就给一条能照着改的消息，不让坏契约静默落盘。"""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ImportFailure(f"自定义契约不是合法的 JSON：{exc}") from exc
    if not isinstance(raw, dict) or not raw:
        raise ImportFailure("自定义契约是空的，或不是对象")
    cfg = dict(raw)
    cfg.setdefault("spec_version", workflow_spec.SPEC_VERSION)
    for key, fallback in (("locked", []), ("standard", []), ("custom", []),
                          ("outputs", {}), ("expose_extra", []), ("profile", ""),
                          ("custom_quota", workflow_custom.DEFAULT_QUOTA)):
        cfg.setdefault(key, fallback)
    for item in cfg.get("standard") or []:
        if isinstance(item, dict):
            item.setdefault("scale", {"kind": "identity"})
    cfg["title"] = title or str(cfg.get("title") or "")
    cfg["workflow"] = f"imported/{slug}.json"
    try:
        parsed = workflow_spec.parse(cfg)
    except (workflow_spec.SpecError, ValueError, KeyError, TypeError) as exc:
        detail = exc.detail().get("message") if hasattr(exc, "detail") else str(exc)
        raise ImportFailure(f"自定义契约不合法：{detail}") from exc
    for text in parsed.get("warnings") or []:
        workflow_build.note(f"契约提示：{text}")
    return cfg


def import_workflow(data: Any, model_id: str = "", title: str = "", name: str = "",
                    profile: str = "", overwrite: bool = False,
                    tags: Any = None, description: str = "", cover: str = "",
                    contract: Any = None, auto_design: bool = False) -> dict:
    """导入并注册。返回 {model, workflow, contract_bytes, report, notes}。

    `contract` 只给「专家模式」用：传了就按用户写的契约落盘，跳过自动反推；
    `auto_design` 让导入顺带生成一版面板（按分类内核的建议），省掉「导完再去设计器
    逐项点」这一步；不给（脚本 / 画布 / 老接口）行为完全不变。
    """
    workflow, notes = parse_document(data)
    slug = slug_of(name or title or model_id.split("/")[-1])
    label = str(title or name or slug)
    raw_id = str(model_id or "").strip()
    if raw_id.startswith(MODEL_PREFIX):
        raw_id = raw_id[len(MODEL_PREFIX):]
    final_id = MODEL_PREFIX + ascii_slug(raw_id or label)
    if final_id in {row.get("id") for row in imported_models()} and not overwrite:
        raise ImportFailure(f"模型 {final_id} 已存在；要覆盖请带 overwrite=true")

    if contract is not None:
        cfg, more = validate_contract(contract, slug, label), []
        more.append("使用了专家模式提供的自定义契约（跳过自动反推）")
        if not (cfg.get("standard") or cfg.get("custom")):
            raise ImportFailure("自定义契约里没有可调参数，接入后没法用")
    else:
        cfg, more = build_contract(workflow, slug, label, profile)
    auto_stats = None
    if auto_design and contract is None:
        try:
            from . import param_studio   # 延迟导入：param_studio 反过来会引用本模块
            auto = param_studio.autopanel(workflow, {"workflow": f"imported/{slug}.json"},
                                          str(cfg.get("profile") or ""), cfg)
            cfg = auto["contract"]
            auto_stats = auto["stats"]
            more.append("已按建议自动适配面板：开放 %d 项（标准 %d / 自定义 %d）、固定 %d、隐藏 %d"
                        % (auto_stats.get("open", 0), auto_stats.get("standard", 0),
                           auto_stats.get("custom", 0), auto_stats.get("fixed", 0),
                           auto_stats.get("hidden", 0)))
            more.extend(auto.get("warnings") or [])
        except Exception as exc:  # noqa: BLE001 - 适配失败不该让导入失败
            more.append("自动适配面板失败（保留自动反推结果）：" + str(exc))
    wf_path = IMPORT_DIR / f"{slug}.json"
    cfg_path = IMPORT_DIR / f"{slug}.config.json"
    if wf_path.is_file() and not overwrite:
        raise ImportFailure(f"工作流文件 imported/{slug}.json 已存在；要覆盖请带 overwrite=true")

    _atomic_write(wf_path, json.dumps(workflow, ensure_ascii=False, indent=1))
    _atomic_write(cfg_path, json.dumps(cfg, ensure_ascii=False, indent=2))

    entry = catalog_entry(final_id, slug, label, cfg, workflow)
    if description:
        entry["description"] = str(description).strip()[:300]
    tag_list = normalize_tags(tags)
    if tag_list:
        entry["tags"] = tag_list
    cover_url = _normalize_cover(cover)
    if cover_url:
        entry["cover"] = cover_url
    rows = [row for row in _catalog_read().get("models") or [] if isinstance(row, dict)]
    rows = [row for row in rows if row.get("id") != final_id] + [entry]
    _catalog_write(rows)
    return {
        "model": entry,
        "workflow": f"imported/{slug}.json",
        "contract": f"imported/{slug}.config.json",
        "auto": auto_stats,
        "models": _model_warnings(workflow, cfg),
        "report": _safe_report(cfg),
        "notes": notes + more,
    }


def normalize_tags(tags: Any) -> list[str]:
    """标签：字符串按逗号/空白切，列表逐个收；去重、去空、限长限量。"""
    if isinstance(tags, str):
        tags = re.split(r"[,，、\s]+", tags)
    if not isinstance(tags, list):
        return []
    out: list[str] = []
    for tag in tags:
        text = str(tag or "").strip()[:16]
        if text and text not in out:
            out.append(text)
    return out[:8]


def _normalize_cover(value: Any) -> str:
    """效果示例图：必须是本站素材 URL（/assets/…）或空。别的路径一律不收，
    否则目录就变成了任意图片外链的存放处。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if not text.startswith("/assets/") or ".." in text:
        raise ImportFailure("效果示例图要先上传（/api/upload），只接受 /assets/ 开头的本站地址")
    return text


def _spec_entries_of(model: dict) -> set:
    """契约参数名集合；读不到契约就返回空集（默认值编辑时按声明里的键兜底）。"""
    try:
        spec = workflow_spec.load(str(model.get("workflow") or ""))
    except Exception:  # noqa: BLE001 - 契约坏了不该把编辑接口打成 500
        return set()
    return set((spec.get("entries") or {}).keys())


def _set_builtin_cover(wanted: str, payload: dict, rows: list) -> dict:
    """内置/云端只读模型：只把效果示例写进覆盖层，别的一律拒绝。

    随版本分发的清单不能写，所以只往 data/gen_catalog.json 塞一条 {"id, cover}；
    gen_catalog 构建目录时按 id 把它盖到只读条目上，其余字段仍来自清单——升级
    不丢、也不会让人误以为这个模型能改名/停用/改参数。只认 cover，其他键拒绝。
    """
    extra = set(payload or {}) - {"cover"}
    if extra:
        raise ImportFailure(
            f"{wanted} 是目录里的只读模型（随版本或云端目录下发），"
            "只能自定义效果示例，不能改名 / 停用 / 改参数；"
            f"本次多带了 {', '.join(sorted(extra))}。要定制请复制它的工作流后重新导入成 custom/* 模型")
    cover = _normalize_cover(payload.get("cover"))
    hit = next((row for row in rows if row.get("id") == wanted), None)
    if hit is None:
        hit = {"id": wanted}
        rows.append(hit)
    if cover:
        hit["cover"] = cover
    else:
        hit.pop("cover", None)
        if len(hit) == 1:        # id + 空 cover 的覆盖行没意义，删掉恢复清单默认
            rows.remove(hit)
    _catalog_write(rows)
    gen_catalog.invalidate()     # 目录缓存按 mtime 失效；显式清一把防同秒写入读到旧值
    return {"id": wanted, "cover": cover}


def update_model(model_id: str, payload: dict) -> dict:
    """编辑模型对外的「门面」：名称、说明、分类标记、参数默认值。

    分类标记与说明是给调用方（画布菜单、接入页、外部脚本）看的；默认值只有
    显式覆盖（default_overridden）才会在调用时注入，反推出来的默认值不动——
    否则导入一次就悄悄改了生成结果。
    """
    wanted = str(model_id or "").strip()
    rows = [row for row in _catalog_read().get("models") or [] if isinstance(row, dict)]
    hit = next((row for row in rows if row.get("id") == wanted), None)
    # 只读模型随版本发布，不属于用户数据：只开放效果示例（写进覆盖层），
    # 改名/停用/改参数仍拒绝，见 _set_builtin_cover。设过封面的内置模型在覆盖层
    # 里有一行 {id, cover}，没有 provider，也要走这条分流，否则第二次设/撤销封面
    # 会误落到下面的「不是导入的工作流」。只认 builtin/ 前缀，绝不碰用户导入模型
    # （gen_catalog.model 有去前缀的别名匹配，直接拿它判会把 custom/e2e-edit 误伤）。
    if wanted.startswith("builtin/"):
        return _set_builtin_cover(wanted, payload, rows)
    if not hit:
        raise ImportFailure(f"目录里没有这个模型：{wanted}")
    if str(hit.get("provider") or "") != "comfy-local":
        raise ImportFailure(f"{wanted} 不是导入的工作流，不能从这里编辑")

    if "label" in payload:
        label = str(payload.get("label") or "").strip()
        if not label:
            raise ImportFailure("名称不能为空")
        hit["label"] = label[:60]
    if "description" in payload:
        hit["description"] = str(payload.get("description") or "").strip()[:300]
    if "tags" in payload:
        hit["tags"] = normalize_tags(payload.get("tags"))
    if "enabled" in payload:
        hit["enabled"] = bool(payload.get("enabled"))
    if "cover" in payload:
        cover = _normalize_cover(payload.get("cover"))
        if cover:
            hit["cover"] = cover
        else:
            hit.pop("cover", None)

    defaults = payload.get("defaults")
    if isinstance(defaults, dict) and defaults:
        entries = _spec_entries_of(hit)
        params = dict(hit.get("params") or {})
        for name, value in defaults.items():
            name = str(name)
            if entries and name not in entries:
                raise ImportFailure(f"契约里没有参数 {name}")
            decl = params.get(name)
            if not isinstance(decl, dict):
                continue
            if value is None or value == "":
                decl.pop("default", None)
                decl.pop("default_overridden", None)
            else:
                decl["default"] = value
                decl["default_overridden"] = True
        hit["params"] = params

    _catalog_write(rows)
    return hit


def remove(model_id: str, purge: bool = False) -> dict:
    """摘掉目录登记。`purge=true` 才把工作流文件挪进 imported/.trash（不真删）。"""
    wanted = str(model_id or "").strip()
    rows = [row for row in _catalog_read().get("models") or [] if isinstance(row, dict)]
    hit = next((row for row in rows if row.get("id") == wanted), None)
    # 内置模型设过效果示例后，覆盖层里只有 {id, cover}，没有 provider/workflow。
    # 这类行不能当导入工作流撤下（否则 _catalog_write 会删掉用户的封面），
    # 目录里仍是只读模型，按只读口径拒绝。
    is_builtin = gen_catalog.model(wanted) is not None
    if not hit or (is_builtin and str(hit.get("provider") or "") != "comfy-local"):
        if is_builtin:
            raise ImportFailure(
                f"{wanted} 是目录里的只读模型（随版本或云端目录下发），不能移除；"
                "画布菜单里的目录模板一直可用，不需要也不会占你的目录")
        if not hit:
            raise ImportFailure(f"目录里没有这个导入模型：{wanted}")
    if not str(hit.get("provider") or "") == "comfy-local":
        raise ImportFailure(f"{wanted} 不是导入的工作流，不能从这里撤下")
    _catalog_write([row for row in rows if row.get("id") != wanted])

    moved = []
    if purge:
        TRASH_DIR.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        for rel in (hit.get("workflow"), hit.get("contract")):
            path = (config.WORKFLOW_DIR / str(rel or "")).resolve()
            if not rel or not path.is_file():
                continue
            try:
                os.replace(path, TRASH_DIR / f"{path.stem}.{stamp}{path.suffix}")
                moved.append(path.name)
            except OSError:
                continue
    return {"removed": wanted, "moved": moved,
            "note": "工作流文件已保留在 workflows/imported/（purge=true 才会挪进 .trash）"
                    if not purge else "文件已挪进 workflows/imported/.trash/"}


def catalog_unused() -> list[dict]:
    """目录里指向不存在文件的历史条目，便于自查（不自动清理）。"""
    return [row for row in gen_catalog.models(provider="comfy-local")
            if not (config.WORKFLOW_DIR / str(row.get("workflow") or "")).is_file()]
