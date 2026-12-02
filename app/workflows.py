# -*- coding: utf-8 -*-
"""ComfyUI 工作流注册表与参数注入。

工作流放在 workflows/ 下（保持与旧工程相同的 canvas/ 子目录命名，方便直接复制）。
画布提交的参数形如 {"138": {"text": "..."}, "261.width": 1024}：
  - key 是节点号时，合并到该节点 inputs；
  - key 是 "节点号.字段" 时，写嵌套字段（如 resize_type.multiplier）；
  - value 为 None 时删除该字段；
  - value 带 class_type/inputs 时，作为新节点插入。
"""
from __future__ import annotations

import json
import os
import random
import re
from pathlib import Path
from typing import Any, Optional

from fastapi import HTTPException

from . import comfy, config, workflow_models, workflow_probe, workflow_slots, workflow_spec

# 允许一层子目录：canvas/（内置模板）与 imported/（用户导入）。层级上限仍是 2 段，
# 绝对路径与 `..` 由 _safe_rel 单独挡掉。
NAME_RE = re.compile(r"^[a-zA-Z0-9_\.\-\u4e00-\u9fa5]+(?:/[a-zA-Z0-9_\.\-\u4e00-\u9fa5]+)?\.json$")
MAX_NAME_DEPTH = 2


def _safe_rel(name: str) -> str:
    raw = str(name or "").strip().replace("\\", "/")
    if raw.startswith("/") or ".." in raw.split("/"):
        raise HTTPException(status_code=400, detail="非法的工作流名称")
    if not NAME_RE.match(raw):
        raise HTTPException(status_code=400, detail="非法的工作流名称")
    if len([part for part in raw.split("/") if part]) > MAX_NAME_DEPTH:
        raise HTTPException(status_code=400, detail="工作流目录层级过深")
    return raw


def path_of(name: str):
    rel = _safe_rel(name)
    target = (config.WORKFLOW_DIR / rel).resolve()
    root = config.WORKFLOW_DIR.resolve()
    if root not in target.parents and target != root:
        raise HTTPException(status_code=400, detail="非法的工作流路径")
    return target


def list_workflows() -> list[dict]:
    root = config.WORKFLOW_DIR
    if not root.is_dir():
        return []
    items = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [item for item in dirnames if not item.startswith("_")]  # _spec 等内部目录不参与列表
        for filename in sorted(filenames):
            if not filename.endswith(".json") or filename.endswith(".config.json"):
                continue
            full = Path(dirpath) / filename
            rel = full.relative_to(root).as_posix()
            cfg_path = full.with_suffix("").as_posix() + ".config.json"
            title = filename.replace(".json", "")
            if os.path.isfile(cfg_path):
                try:
                    with open(cfg_path, "r", encoding="utf-8") as handle:
                        title = (json.load(handle) or {}).get("title") or title
                except (OSError, json.JSONDecodeError):
                    pass
            items.append({
                "name": rel,
                "title": title,
                "size": full.stat().st_size,
                "modified_at": int(full.stat().st_mtime * 1000),
            })
    items.sort(key=lambda item: (0 if item["name"].startswith("canvas/") else 1, item["name"]))
    return items


def load(name: str) -> dict:
    target = path_of(name)
    if not target.is_file():
        raise HTTPException(status_code=404, detail=f"工作流不存在：{name}")
    try:
        with open(target, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=500, detail=f"工作流读取失败：{exc}") from exc
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="工作流不是 ComfyUI API 格式")
    return workflow_models.localize(data)


def list_bundle() -> dict:
    return {"workflows": list_workflows(), "root": str(config.WORKFLOW_DIR)}


def _set_dotted(inputs: dict, key: str, value: Any) -> None:
    parts = [part for part in str(key).split(".") if part]
    if not parts:
        return
    if len(parts) == 1:
        inputs[parts[0]] = value
        return
    cursor = inputs
    for part in parts[:-1]:
        child = cursor.get(part)
        if not isinstance(child, dict):
            child = {}
            cursor[part] = child
        cursor = child
    cursor[parts[-1]] = value


def apply_params(workflow: dict, params: Optional[dict]) -> dict:
    for node_id, node_inputs in (params or {}).items():
        key = str(node_id)
        if "." in key:
            head, _, rest = key.partition(".")
            if head not in workflow:
                continue
            node = workflow[head]
            node.setdefault("inputs", {})
            _set_dotted(node["inputs"], rest, node_inputs)
            continue

        if not isinstance(node_inputs, dict):
            continue
        if "class_type" in node_inputs and "inputs" in node_inputs:
            workflow[key] = {
                "class_type": str(node_inputs.get("class_type")),
                "inputs": node_inputs.get("inputs") or {},
                "_meta": node_inputs.get("_meta") or {"title": str(node_inputs.get("class_type"))},
            }
            continue
        if key not in workflow:
            continue
        node = workflow[key]
        node.setdefault("inputs", {})
        inputs = node["inputs"]
        for input_name, value in node_inputs.items():
            name = str(input_name)
            if value is None:
                inputs.pop(name, None)
                continue
            if "." in name:
                # H3 的 autogrow 组（ref_images.ref_image_3 这类）在 API 格式里是扁平点号键。
                # 这里若走 _set_dotted 会写成嵌套 dict，ComfyUI 只认模板里原有的那几个扁平键，
                # 第 4 张参考图会静默丢失（报错是 <Picture 4> is not connected）。
                inputs[name] = value
                continue
            _set_dotted(inputs, name, value)
    return workflow


def build_workflow(request: dict) -> tuple[dict, dict]:
    """根据任务请求生成最终 workflow，返回 (workflow, meta)。

    参数分两条通道（见 app/workflow_spec.py）：
      - request["vars"]：标准变量名，经 spec 映射 + 单位换算后写入节点（推荐）
      - request["params"]：节点号补丁，保留给既有前端；命中 locked 会直接 400
    strict_spec=true 时，未在契约里声明的节点字段也报 400。
    """
    workflow_json = request.get("workflow_json")
    if isinstance(workflow_json, dict):
        workflow = json.loads(json.dumps(workflow_json))
        meta = {"workflow_name": "", "inline": True}
    else:
        name = str(workflow_json or request.get("workflow") or "")
        if not name:
            raise HTTPException(status_code=400, detail="缺少 workflow_json")
        workflow = load(name)
        meta = {"workflow_name": _safe_rel(name), "inline": False}

    strict = bool(request.get("strict_spec"))
    spec, spec_note = _load_spec(meta.get("workflow_name") or "", workflow, strict)
    raw_params = request.get("params") if isinstance(request.get("params"), dict) else {}
    # output_route 是虚拟参数（画布旧格式会把它塞在 params 里）：不是节点补丁，别写进图
    params = {key: value for key, value in raw_params.items() if key != "output_route"}
    # 「显式给了种子」= 给了一个**正数**。画布把「随机」写成 -1 传过来，那是语义标记
    # 不是种子值：按存在性判定会让后面整图跳过随机化，-1 原样落进 KSampler，
    # ComfyUI 校验 min=0 直接拒单（2026-11-28 06 号 MOSS 实测：Value -1 smaller than min of 0）。
    explicit_seed = _fixed_seed((request.get("vars") or {}).get("seed")) or _touches_seed(params)
    if spec:
        # 契约落点体检（必须在摘链之前：摘链会删掉没传的槽，之后就看不出「契约说
        # 有、模板里没有」）。节点号对不上时 apply_params 会静默丢弃素材与参数，
        # 组装仍返回 200，用户只看到「参考图没生效」，日志里零线索。
        stale = workflow_spec.missing_targets(workflow, spec)
        if stale:
            preview = "、".join(stale[:4])
            more = f" 等 {len(stale)} 处" if len(stale) > 4 else ""
            raise HTTPException(
                status_code=400,
                detail=f"工作流契约与模板不匹配：{preview}{more}。"
                       f"模板可能被改名、替换或改过节点号，请重新导入该工作流。")
        # 本次真正填了哪些素材槽：窄接口是 vars 里的 ref_* 键，画布 compose 路径
        # 由 resource_spec 按契约算好随请求带来（底图走 values.source，不在 vars 里）。
        # 这个集合在写参数**之前**就要用来摘链：等 params 把没传的槽写成 null，
        # 中间那层 ImageScaleToTotalPixels 会变成没有 image 的空壳，ComfyUI 直接 400。
        provided = {str(key) for key in (request.get("vars") or {})}
        provided |= {str(name) for name in (request.get("provided_slots") or [])}
        early: list[str] = []
        if any(key.startswith(workflow_slots.REF_VAR_PREFIX) for key in provided):
            early = workflow_slots.prune_unprovided(workflow, spec, provided)
            if early:
                meta.setdefault("spec", {})["pruned_unprovided"] = early
        try:
            set_map, report = workflow_spec.normalize(spec, request, workflow, strict=strict)
        except workflow_spec.SpecError as exc:
            raise HTTPException(status_code=400, detail=exc.detail()) from exc
        workflow = apply_params(workflow, _params_from_set(set_map))
        workflow_spec.enforce_locked(workflow, spec)
        meta["spec"] = {key: value for key, value in report.items() if key != "set"}
        if early:
            meta["spec"]["pruned_unprovided"] = early
        # 没传的槽位若还指着契约里的占位素材，整张图会被 ComfyUI 判"文件不存在"；
        # 只摘仍等于 default 的那些，模板自带的真实素材不动。
        pruned = workflow_slots.prune_defaults(workflow, spec)
        if pruned:
            meta["spec"]["pruned"] = pruned
        meta["spec_locked"] = len(spec.get("locked") or [])
        meta["spec_version"] = spec.get("version")
        # 必填槽被摘空就别往下跑了：ComfyUI 只会回一句节点执行错误，
        # 用户看不出「少传了音频/接续源」。这里直接说缺哪一项。
        lacking = workflow_slots.missing_required(workflow, spec)
        if lacking:
            raise HTTPException(
                status_code=400,
                detail=f"缺少必填素材：{'、'.join(lacking)}")
    else:
        workflow = apply_params(workflow, params)
        meta["spec"] = {"disabled": spec_note}

    # 参数只走两条通道：vars（标准变量，按契约映射）与 params（节点号补丁）。
    # 旧的 Z-Image 专用回填（prompt/width/height 写死节点 23/144）已删除：
    # 那些节点号只存在于已下线的 Z-Image 模板，留着只会对新工作流做错位静默写入。
    # inline 工作流没有契约、prune_defaults 不会跑，画布自带的占位 loader 会整张图 400；
    # 提交前统一修一次，并把修了什么记进 meta（快照可审计）。
    repaired = workflow_slots.repair_media_loaders(workflow)
    if repaired:
        meta.setdefault("spec", {})["repaired"] = repaired
    _randomize_seeds(workflow, skip=explicit_seed or _locked_seed_nodes(spec))
    # 随机那一步只处理「没给种子」的节点；显式种子与模板原值都是原样进来的，
    # 统一在这里按落点节点的声明上限收一次（rgthree Seed 声明 2^50，收不住整单被拒）。
    _clamp_seeds(workflow)

    # 输出路数：用户选「关闭二采」时，把二采那一路连同它独有的采样器/加载器
    # 整条删掉再提交。只删 SaveImage 是没用的——没人接收的采样器照样占显存跑一次。
    # 放在所有参数写回之后，快照里记下的就是真正吃进 ComfyUI 的那一份图。
    mode = str(request.get("output_route") or raw_params.get("output_route") or "").strip()
    if mode in ("primary", "early"):
        routes = workflow_probe.output_routes(workflow)
        workflow, dropped = workflow_probe.prune_for_route(workflow, routes, mode)
        meta.setdefault("spec", {})["output_route"] = {
            "mode": mode, "kept": workflow_probe.keep_nodes(routes, mode),
            "dropped": dropped,
        }

    # 静音出片：只认显式 mute_audio=true。H3 音画同出，音频 latent 是采样的一部分，
    # 「不喂参考音频」不等于「没有声音」——无参考音频时恰恰应该按提示词里的
    # overall_soundscape / non_diegetic_music 生成音效与配乐（基座必须是 hybrid；
    # ref2va pruned 裁剪版没有这条路径，会退化成白噪声，那是模板/基座问题，
    # 不是「没有音频条件」）。所以绝不因为「没给参考音频」就自动摘音轨，
    # 那会把正常按提示词生成的声音也一起干掉。
    # 摘音轨的方式：VHS_VideoCombine 的 audio 是可选输入，不接就出纯视频画面。
    if _wants_mute(request, raw_params):
        muted = _strip_output_audio(workflow)
        if muted:
            meta.setdefault("spec", {})["mute_audio"] = muted
    return workflow, meta


_MUTE_TRUE = {"1", "true", "yes", "on"}


def _wants_mute(request: dict, raw_params: dict) -> bool:
    """请求声明要静音（顶层 mute_audio 或 params 里的同名虚拟参数）。"""
    for value in (request.get("mute_audio"), raw_params.get("mute_audio")):
        if isinstance(value, bool):
            if value:
                return True
        elif str(value or "").strip().lower() in _MUTE_TRUE:
            return True
    return False


def _strip_output_audio(workflow: dict) -> list[str]:
    """摘掉输出节点（VHS_VideoCombine / CreateVideo / SaveVideo 系）的可选 audio 输入。

    只碰「音频进输出节点」这一条边，上游的采样/解码支路一律不动——VAEDecodeAudio
    还挂在图里没关系，ComfyUI 只执行有下游的节点，音频解码没人接收就不会跑。
    返回动过的节点号清单。
    """
    touched: list[str] = []
    for node_id, node in workflow.items():
        if not isinstance(node, dict):
            continue
        class_type = str(node.get("class_type") or "").lower()
        if not any(hint in class_type for hint in
                   ("vhs_videocombine", "createvideo", "savevideo")):
            continue
        inputs = node.get("inputs")
        if isinstance(inputs, dict) and "audio" in inputs:
            inputs.pop("audio", None)
            touched.append(str(node_id))
    return touched


def _load_spec(name: str, workflow: dict, strict: bool):
    """取契约。inline 工作流无契约；契约写错按 strict 决定阻断还是降级运行。"""
    if not name:
        return None, "inline"
    try:
        spec = workflow_spec.load(name, workflow)
    except (workflow_spec.SpecError, OSError, json.JSONDecodeError) as exc:
        if strict:
            if isinstance(exc, workflow_spec.SpecError):
                detail = exc.detail()
            else:
                detail = {"code": "bad_spec", "message": str(exc)}
            raise HTTPException(status_code=400, detail=detail) from exc
        return None, f"spec 解析失败，已降级为无契约运行：{exc}"
    spec = workflow_models.localize(spec)
    return (spec if spec.get("entries") or spec.get("locked") else None), "empty"


def _params_from_set(set_map: dict) -> dict:
    """把 {(node, input|None): value} 还原成 apply_params 认识的节点号结构。"""
    out: dict = {}
    for (node, key), value in set_map.items():
        if key is None:
            out[node] = value
            continue
        out.setdefault(node, {})[key] = value
    return out


def _fixed_seed(value) -> bool:
    """正数才算「用户挑定的固定种子」；-1 / 0 / 空 都是随机语义。

    与 h3_engine.seed.fixed 同一条约定，但这里不 import 那个模块：workflows 是
    工作流组装的底层，不该为了一个 int>0 判断反向依赖引擎层。
    """
    if isinstance(value, bool) or value is None:
        return False
    try:
        return int(value) > 0
    except (TypeError, ValueError):
        return False


def _touches_seed(params: dict) -> bool:
    """节点补丁里是否写死了种子（同样只认正数）。

    两种写法都要看：`{"9": {"seed": 1}}` 与 `{"9.seed": 1}`。旧实现只看前者，
    用点号写法传固定种子的请求会走到「全图随机」，用户的固定种子静默失效。
    """
    for key, body in params.items():
        name = str(key)
        if name.endswith(".seed") or name.endswith(".noise_seed"):
            if _fixed_seed(body):
                return True
            continue
        if not isinstance(body, dict):
            continue
        for field in ("seed", "noise_seed"):
            if field in body and _fixed_seed(body.get(field)):
                return True
    return False


def _locked_seed_nodes(spec: Optional[dict]) -> set:
    if not spec:
        return set()
    return {item["node"] for item in spec.get("locked") or [] if item["input"] in ("seed", "noise_seed")}


def _randomize_seeds(workflow: dict, skip=False) -> None:
    """请求没有显式给 seed 时，给采样器换一个随机种子，避免重复出同一张图。

    skip：
      - True：用户显式给了固定种子 → 全图正数保留；但负数（-1/0 这类「随机」标记）
        必须换掉，KSampler 的 seed 声明 min=0，-1 提交上去整单被拒。
      - 集合：契约里 locked 的 seed 节点号，这些节点整条不动（值由 enforce_locked 写回）。

    随机上限按节点字段在 object_info 里的真实声明走：全量节点里 100/366 个
    seed 是 INT32（如 LongCatVoiceCloneTTS），固定按 32 位上限随机会把这些
    节点必拒单（验收实测 4070942552 > max 2147483647）；反过来 KSampler /
    RandomNoise 是 UINT64，32 位随机虽然合法但白白压扁种子空间。查不到
    （离线 / 未知节点）保持 32 位保守值。
    """
    frozen = skip is True
    skip_nodes = set() if frozen else set(skip or ())
    for node_id, node in workflow.items():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        class_type = str(node.get("class_type") or "")
        for field in ("seed", "noise_seed"):
            value = inputs.get(field)
            if not isinstance(value, int) or isinstance(value, bool):
                continue
            if frozen and value > 0:
                continue
            # locked 节点也只在值合法时跳过：契约里锁着 -1（krea2 那两个模板就是）
            # 时照旧会被写成负数，跳过它就等于放一张必拒单的图出去。
            if node_id in skip_nodes and value > 0:
                continue
            maximum = 4294967295
            if class_type:
                try:
                    decl = comfy.input_decl(class_type, field)
                    declared = (decl or {}).get("max")
                    if isinstance(declared, (int, float)) and declared >= 1:
                        maximum = int(declared)
                except Exception:  # noqa: BLE001 - 离线时保持 32 位
                    pass
            # ComfyUI 的 KSampler seed 声明是 UINT64（max=2^64-1），但项目自己的
            # seed 校验上限是 2^53-1（gen_api.COMFY_SEED_MAX，JS 安全整数）。
            # 直接按节点声明随机会生成 8.1e18 这类大整数，提交时被 own validator
            # 以 out_of_range 拒单（moss-t2i / qwen21-t2i 默认 seed=-1 必现）。
            # 取两者较小值：INT32 节点仍按节点上限，UINT64 节点收敛到安全上限。
            maximum = min(maximum, 9007199254740991)
            inputs[field] = random.randint(1, maximum)


def _clamp_seeds(workflow: dict) -> None:
    """提交前最后一道闸：把超限的 seed 压回落点节点声明的上限。

    写进来的种子有三条来源——契约变量、节点补丁、模板原值，任意一条都可能带进
    ComfyUI 不认的数。实测 2026-11-22：`Seed (rgthree)` 在 object_info 里声明
    2^50，节点补丁按 2^53-1 随出的 7790424715767206 被整单拒绝
    （"Value ... bigger than max of 1125899906842624"）。随机那条路已经先查了
    声明上限，这一遍不管值从哪来都收一次，过量才动，合法的种子一个不碰。
    """
    for node in workflow.values():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        class_type = str(node.get("class_type") or "")
        for field in ("seed", "noise_seed"):
            value = inputs.get(field)
            if not isinstance(value, int) or isinstance(value, bool):
                continue
            # 声明可能是 UINT64（2^64-1），但前端是 JS：超过 2^53-1 无法精确往返。
            maximum = 9007199254740991
            if class_type:
                try:
                    declared = (comfy.input_decl(class_type, field) or {}).get("max")
                    if isinstance(declared, (int, float)) and declared >= 1:
                        maximum = min(int(declared), maximum)
                except Exception:  # noqa: BLE001 - 离线时只按 JS 安全整数收
                    pass
            if value > maximum:
                inputs[field] = maximum
