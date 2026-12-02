# -*- coding: utf-8 -*-
"""从任意 ComfyUI API 工作流反推参数契约（spec v2）。

这是导入器与将来"上传工作流"接口共用的分类内核：把每个可写标量字段分到
locked / standard / custom / pool 四个桶。判定顺序是——素材节点看下游语义 →
采样基线与模型文件名直接锁死 → 命中标准变量且落在开放面内 → custom 目录预设 →
其余一律固定。产出 config.json 的部分在 app/workflow_build.py。

分类不猜"用户大概想调什么"：能被标准变量表达且属于开放面的才开放，
模型/LoRA/采样链/输出设置一律固定，自定义参数只认目录预设或作者显式声明。
"""
from __future__ import annotations

from . import gen_semantic, workflow_custom, workflow_spec, workflow_vars

MODEL_EXT = (".safetensors", ".pth", ".ckpt", ".pt", ".bin", ".gguf", ".onnx")
LOADER_HINTS = ("Loader", "LoadImage", "LoadAudio", "LoadVideo", "LoadText", "LoadDiffusion")
OUTPUT_HINTS = ("SaveImage", "SaveVideo", "VHS_VideoCombine", "PreviewImage", "SaveAudio")
# 固定不可调的实现细节：调了会改变画质基线或直接报错
LOCKED_INPUTS = {
    "sampler_name", "scheduler", "sigmas", "precision", "weight_dtype", "attention",
    "pix_fmt", "codec", "format", "filename_prefix", "save_metadata", "save_output",
    "device", "type", "mode", "enable_temporal_chunking", "force_unload", "bypass_tiling",
    "tile_axis", "align", "frame_padding_mode", "refine_steps", "verbose", "debug",
    "multiple", "bit_depth", "loop_count", "pingpong", "trim_to_audio", "resolution_steps",
    "upload", "speak_and_recognation", "extra_tokens", "min_tokens", "start_percent",
    "end_percent", "selection", "dense_blocks", "sink_conditioning", "grounding_px",
    "expression", "control",
}
MEDIA_LOADERS = ("LoadImage", "LoadVideo", "LoadAudio", "VHS_LoadVideo")
# 素材节点的兜底语义：下游没有更具体的语义（首帧/参考图 N）时，它就是「输入图/源素材」。
# 没有这条兜底，单图编辑模板（LoadImage → VAEEncode）会被整条锁死，导入后换不了底图。
FALLBACK_SLOTS = {
    "LoadImage": ["input_image"] + [f"ref_image_{index}" for index in range(1, 10)],
    "LoadAudio": ["source_audio"] + [f"ref_audio_{index}" for index in range(1, 4)],
    "LoadVideo": ["source_video"] + [f"ref_video_{index}" for index in range(1, 4)],
    "VHS_LoadVideo": ["source_video"] + [f"ref_video_{index}" for index in range(1, 4)],
}
# 采样基线三件套：调了会同时要求改 scheduler / LoRA，属画质基线而非创作参数。
NOT_AUTO_STANDARD = {"steps", "denoise", "cfg", "fps"}
# 支持 ComfyUI autogrow 动态槽的节点类：上限由类决定（ComfyUI 的 object_info 里
# `min:0 / max:9`），但**声明几个槽以工作流 JSON 自己写的为准**：
#   1. `_meta.libtv_slots` 显式声明（API 格式导出会丢掉没接线的槽，只能这样带）；
#   2. 节点 inputs 里已有的 `ref_images.ref_image_N` 键（UI 格式转换会数进来）；
#   3. 两处都没有才退到这里的类上限。
# 历史上这里是「一律补满 9」，导致一张只按 6 张图设计的模板导入后显示 9 个图位。
AUTOGROW_SLOTS = {
    "MiniMaxH3ReferenceToVideo": {"ref_images": 9, "ref_videos": 3, "ref_audios": 3},
}
# 节点 `_meta` 里声明素材槽数量的键：`{"ref_images": 6, "ref_videos": 3}`
SLOT_DECL_KEY = "libtv_slots"
SLOT_VAR = {
    "ref_images": ("ref_image_", "image"),
    "ref_videos": ("ref_video_", "video"),
    "ref_audios": ("ref_audio_", "audio"),
}
IMPORTANCE = {
    "cfg": 92, "guidance": 92, "guidance_scale": 92, "denoise": 86, "steps": 82,
    "strength_model": 74, "strength_clip": 74, "strength": 74, "megapixels": 76,
    "aspect_ratio": 76, "batch_size": 62, "ref_image_size": 66, "sharpen": 56,
    "upscale_by": 62, "tile_size": 18, "tile_overlap": 14, "overlap": 18, "crf": 28,
}
DEFAULT_IMPORTANCE = 40
GROUP_ORDER = ["text", "media", "size", "time", "sampling", "post"]


def is_api_format(data) -> bool:
    if not isinstance(data, dict) or not data:
        return False
    for node in data.values():
        if not isinstance(node, dict) or "class_type" not in node:
            return False
    return True


def is_model_file(value) -> bool:
    return isinstance(value, str) and value.lower().endswith(MODEL_EXT)


def collect_fields(workflow: dict) -> list[dict]:
    """列出所有可写的标量字段；(node, input) 唯一。连线（list）不算。"""
    items = []
    for node_id, node in workflow.items():
        for name, value in (node.get("inputs") or {}).items():
            if isinstance(value, list):
                continue
            items.append({"node": str(node_id), "input": name, "value": value,
                          "class_type": str(node.get("class_type") or "")})
    return items


def should_lock(field: dict) -> tuple[bool, str]:
    """明确必须固定的字段：模型/资产文件名、采样链细节、输出设置、连线开关。"""
    if is_model_file(field["value"]):
        return True, "模型/资产文件名，改动即换底模"
    if field["input"] in LOCKED_INPUTS:
        return True, f"{field['input']} 属采样链实现细节，调整会破坏画质基线"
    if any(field["class_type"].startswith(hint) for hint in LOADER_HINTS) and field["input"] == "image":
        return True, "素材由入参槽位重新接线，不直接改节点"
    if any(field["class_type"].startswith(hint) for hint in OUTPUT_HINTS):
        return True, "输出解析依赖固定设置"
    if isinstance(field["value"], bool):
        return True, "布尔开关决定链路分支，应交由模板作者维护"
    return False, ""


def upstream_nodes(workflow: dict, node_id: str, limit: int = 2000) -> set[str]:
    """一个输出节点上游可达的节点集合（含所有连线来源）。"""
    seen: set[str] = set()
    stack = [str(node_id)]
    while stack and len(seen) < limit:
        node = workflow.get(stack.pop())
        if not isinstance(node, dict):
            continue
        for value in (node.get("inputs") or {}).values():
            if not (isinstance(value, list) and len(value) == 2):
                continue
            upstream = str(value[0])
            if upstream in workflow and upstream not in seen:
                seen.add(upstream)
                stack.append(upstream)
    return seen


def upstream_size(workflow: dict, node_id: str, limit: int = 2000) -> int:
    """输出节点上游可达的节点数。

    用来判断「哪个输出才是成片」。双 SaveImage 的模板很常见，形如
    MOSS 底模直出（406）+ MOSS→Krea2 二次精修（407），两条链共用同一段初采，
    精修那路的上游是直出那路的**超集**（实测 35 vs 23）。按节点号或字典顺序
    取第一个，拿到的是半成品：应用页封面、画布成片都会选错。
    """
    return len(upstream_nodes(workflow, node_id, limit))


def pick_outputs(workflow: dict) -> dict:
    """收集全部输出节点，按「链路深度」排序。

    primary 取上游最多的那个：同一份图被二次精修时，精修版才是交付物。
    图+视频混合的模板也不少，只看第一个会把「其实还能出视频」藏掉，所以
    all 保留全部并按同样规则排序。
    """
    found = []
    for node_id, node in workflow.items():
        kind = output_kind_of(str(node.get("class_type") or ""))
        if kind:
            found.append({"node": str(node_id), "kind": kind})
    if not found:
        return {}
    found.sort(key=lambda item: -upstream_size(workflow, item["node"]))
    # routes 给「一采/二采」的选择用；写进契约只是留档，真正裁剪时按当前节点图重算
    return {"primary": found[0], "all": found, "routes": output_routes(workflow)}


OUTPUT_KIND = {"SaveVideo": "video", "VHS_VideoCombine": "video",
               "SaveImage": "image", "SaveAudio": "audio"}


def output_kind_of(class_type: str) -> str:
    """输出节点 → 产物类型。**按前缀认**，不给同族变体各写一遍映射。

    `SaveAudioMP3`（LongCat 语音克隆）就是漏在精确匹配上的：契约里 standard 一切正常，
    但 `outputs` 判成空，整条模板在目录里没有产物、跑完也不知道结果往哪放。
    """
    name = str(class_type or "")
    for prefix, kind in OUTPUT_KIND.items():
        if name.startswith(prefix):
            return kind
    return ""

# 二采精修（多一个采样器）与二次放大（只多放大/细节节点）是不同的算力开销
SECOND_SAMPLE_HINTS = ("KSampler", "SamplerCustom", "Sampler", "BasicScheduler")
SECOND_POST_HINTS = ("Upscale", "ImageScale", "Detailer", "FaceRestore", "LatentUpscale")
KIND_CN = {"image": "图片", "video": "视频", "audio": "音频"}


def output_routes(workflow: dict) -> list[dict]:
    """识别这份工作流有几条结果路，以及谁是一采、谁是二采。

    「二采」模板很常见：底模生成 → SaveImage（一采直出），再接一个采样器精修 →
    另一个 SaveImage（成片）。两条链共用初采，精修那路的上游是直出那路的超集。
    以前 `pick_outputs` 只挑最深的那路当 primary，另一路照样会执行、照样出图，
    用户既不知道为什么一次跑出两张，也没法「关掉二采省一半时间」。
    这里把每条路标出来，交给用户选（见 route_modes / prune_for_route）。
    """
    workflow = workflow if isinstance(workflow, dict) else {}
    found: list[dict] = []
    for node_id, node in workflow.items():
        kind = output_kind_of(str((node or {}).get("class_type") or ""))
        if not kind:
            continue
        upstream = upstream_nodes(workflow, str(node_id))
        found.append({"node": str(node_id), "kind": kind, "depth": len(upstream),
                      "upstream": upstream})
    if not found:
        return []
    found.sort(key=lambda item: -item["depth"])
    main = found[0]
    others = found[1:]
    if not others:
        # 只有一条输出：压根没有「一采 / 二采」之分，depth 只说明链路长短。
        # 以前这里把整条链当 extra_nodes 去匹配，单输出模板就被标成「二采精修 /
        # 二次放大」（ESRGAN 与 VOSR2+SeedVR2 这类放大工具，结果名一直是「二采精修」，
        # 用户以为跑了两遍）。单路一律叫「成片」，stage 1、only 0。
        return [{"node": main["node"], "kind": main["kind"], "role": "primary",
                 "label": "成片", "stage": 1, "depth": main["depth"], "only": 0}]
    shared = set().union(*(row["upstream"] for row in others)) if others else set()
    extra_nodes = main["upstream"] - shared

    def extra_class(node_id: str) -> str:
        return str((workflow.get(node_id) or {}).get("class_type") or "")

    if any(any(word in extra_class(node) for word in SECOND_SAMPLE_HINTS)
           for node in extra_nodes):
        second_label = "二采精修"
    elif any(any(word in extra_class(node) for word in SECOND_POST_HINTS)
             for node in extra_nodes):
        second_label = "二次放大"
    elif others:
        second_label = "二次处理"
    else:
        second_label = "成片"

    rows: list[dict] = []
    main_row = {"node": main["node"], "kind": main["kind"], "role": "primary",
                "label": second_label, "stage": 2 if second_label != "成片" else 1,
                "depth": main["depth"], "only": len(extra_nodes)}
    rows.append(main_row)
    for index, row in enumerate(others, start=2):
        if row["kind"] != main["kind"]:
            role, label, stage = "extra", KIND_CN.get(row["kind"], row["kind"]) + "输出", 0
        elif second_label != "成片" and (row["upstream"] & main["upstream"]):
            # 不要求严格子集：两路各有自己的 VAEDecode 也很常见，只要共用初采、
            # 且主路多出一段采样/放大，就认定它是「一采直出」那条。
            role = "early"
            label = "一采直出" if "二采" in second_label else "原始结果"
            stage = 1
        else:
            role, label, stage = "parallel", "输出 %d" % index, 1
        rows.append({"node": row["node"], "kind": row["kind"], "role": role,
                     "label": label, "stage": stage, "depth": row["depth"],
                     "only": len(row["upstream"] - main["upstream"])})
    return rows


def route_modes(routes: list) -> list[dict]:
    """给用户的选择项。只有真的存在「一采 + 二采」时才给「关闭二采」。"""
    routes = routes or []
    if len(routes) < 2:
        return []
    early = [row for row in routes if row["role"] == "early"]
    labels = " + ".join(row["label"] for row in routes[:3])
    options = [{"value": "both", "label": f"都保留（{len(routes)} 路输出：{labels}）"}]
    if any(row["role"] in ("primary", "early", "parallel") for row in routes):
        primary = next((row for row in routes if row["role"] == "primary"), routes[0])
        options.append({"value": "primary",
                        "label": f"只留{primary['label']}成片（1 路结果）"})
    if early:
        primary = next((row for row in routes if row["role"] == "primary"), {})
        extra = str(primary.get("label") or "二采精修")
        gain = "省一次采样" if "二采" in extra else "省一轮放大"
        options.append({"value": "early",
                        "label": f"关闭{extra}（只跑{early[0]['label']}，1 张，{gain}）"})
    return options


def keep_nodes(routes: list, mode: str) -> list[str]:
    """某个选择下要保留哪些输出节点。both = 一条不删。"""
    routes = routes or []
    if not routes or mode in ("", "both"):
        return [str(row["node"]) for row in routes]
    if mode == "primary":
        # 「只留成片」= 只保留主路；不同产物类型的额外输出（图 + 视频）也一并停掉，
        # 否则标签上写「1 路结果」实际还是两路。
        return [str(row["node"]) for row in routes if row["role"] == "primary"] or \
               [str(routes[0]["node"])]
    if mode == "early":
        # 「关闭二采」= 只跑一采那条；没有一采路时退化成「除主路以外都留」
        return [str(row["node"]) for row in routes if row["role"] == "early"] or \
               [str(row["node"]) for row in routes if row["role"] != "primary"]
    return [str(row["node"]) for row in routes]


def prune_for_route(workflow: dict, routes: list, mode: str) -> tuple[dict, list[str]]:
    """按选择裁掉整条多余支路（不是只删 Save 节点——留着没人用的采样器照样跑）。

    返回 (新图, 被删掉的节点号)。只保留「留下的输出节点 + 它们的全部上游」，
    所以二采采样器、它独有的模型加载器都会一起消失，ComfyUI 一次都不会执行。
    `both` 是原图，不做任何改动。
    """
    keep = keep_nodes(routes, mode)
    if not routes or mode in ("", "both") or len(keep) >= len(routes):
        return (workflow if isinstance(workflow, dict) else {}), []
    alive: set[str] = set(keep)
    for node_id in keep:
        alive |= upstream_nodes(workflow, node_id)
    dropped = [key for key in workflow if str(key) not in alive]
    out = {str(key): value for key, value in workflow.items() if str(key) in alive}
    return out, dropped


def link_semantics(workflow: dict) -> dict:
    """素材节点号 → (消费者节点, 消费者输入名)。

    槽位语义不在 LoadImage 自己身上，而在它接到哪儿：137.image 接 136.first_frame，
    才说明 137 是「首帧图」；接 136.ref_images.ref_image_0 才是「参考图 1」。
    """
    consumers: dict[str, tuple[str, str]] = {}
    for node_id, node in workflow.items():
        for name, value in (node.get("inputs") or {}).items():
            if isinstance(value, list) and len(value) == 2:
                consumers.setdefault(str(value[0]), (str(node_id), name))
    return consumers


def semantic_of(node_id: str, workflow: dict, consumers: dict, depth: int = 3):
    """顺着下游找素材节点的真实语义，返回 (var_id, 节点, 输入名)。

    291(LoadAudio) → 279.audio（人声分离）→ 240.ref_audios.ref_audio_0 时，
    真语义是「参考音频 1」，不是 279 上的 source_audio。所以 autogrow 槽位命中优先。
    """
    cands: list[tuple[str, str]] = []
    queue = [(node_id, 0)]
    seen = set()
    while queue:
        cur, level = queue.pop(0)
        if cur in seen or level > depth:
            continue
        seen.add(cur)
        hit = consumers.get(cur)
        if not hit:
            continue
        cands.append(hit)
        queue.append((hit[0], level + 1))
    slots = [c for c in cands if c[1].startswith(("ref_images.", "ref_videos.", "ref_audios."))]
    table = workflow_vars.workflow_vars()
    for node, name in slots + cands:
        var_id = workflow_spec.match_var(workflow.get(node) or {}, name)
        if not var_id:
            continue
        # 素材语义只能是素材类变量。LoadImage → GetImageSize+ → 节点 width 这种链上，
        # 会命中标准变量 width，但那是「尺寸推导」不是「这张图是输入图」，认了就会
        # 把动态连线改成固定标量。
        if str((table.get(var_id) or {}).get("type")) not in ("image", "video", "audio"):
            continue
        return var_id, node, name
    return None, None, None


def importance_of(name: str) -> int:
    """参数重要度：先按全名，再按末段（selection.tau → tau）查表。"""
    return IMPORTANCE.get(name) or IMPORTANCE.get(str(name).rsplit(".", 1)[-1]) or DEFAULT_IMPORTANCE


def declared_slot_count(node: dict, group: str) -> int:
    """工作流 JSON 自己声明了几个素材槽（0 = 没声明，交给节点类上限）。

    两处来源，前者优先：
      1. `_meta.libtv_slots[group]`：模板作者显式声明。ComfyUI 的 API 格式导出
         会把「加了但没接线」的 autogrow 槽整个丢掉，这是唯一能把设计意图带进来的地方；
      2. 节点 inputs 里已存在的 `ref_images.ref_image_N` 键（含 null）——UI 格式
         转换会把未接线的槽也数进来，接了几路就是几路。
    """
    if not isinstance(node, dict):
        return 0
    meta = node.get("_meta") if isinstance(node.get("_meta"), dict) else {}
    decl = meta.get(SLOT_DECL_KEY)
    if isinstance(decl, dict) and group in decl:
        try:
            return max(0, int(decl.get(group)))
        except (TypeError, ValueError):
            pass
    prefix = SLOT_VAR[group][0] if group in SLOT_VAR else ""
    if not prefix:
        return 0
    top = -1
    for name in (node.get("inputs") or {}):
        text = str(name)
        head = f"{group}."
        if not text.startswith(head):
            continue
        tail = text[len(head):]
        if not tail.startswith(prefix):
            continue
        index = tail[len(prefix):]
        if index.isdigit():
            top = max(top, int(index))
    return top + 1


def autogrow_entries(workflow: dict, taken: set, used=None) -> list:
    """按节点类的 autogrow 能力补槽位声明，已接线的同一位置不重复。

    `used` 是已经占用的变量名（素材节点兜底会先占 input_image / ref_image_1）；
    同名变量不能声明两遍，否则契约按名字索引时后者会把前者顶掉。

    **数量以 JSON 声明为准**（见 `declared_slot_count`）：模板写了 6 个图槽就只声明
    6 个，不再一律补到节点类上限 9；没写才退回上限。
    """
    used = used or set()
    out = []
    for node_id, node in workflow.items():
        caps = AUTOGROW_SLOTS.get(str(node.get("class_type") or ""))
        if not caps:
            continue
        for prefix, count in caps.items():
            var_prefix = SLOT_VAR[prefix][0]
            want = declared_slot_count(node, prefix) or int(count)
            want = min(int(want), int(count))
            for index in range(want):
                var_id = f"{var_prefix}{index + 1}"
                key = f"{prefix}.{var_prefix}{index}"
                if (str(node_id), key) in taken or var_id in used:
                    continue
                out.append({"var": var_id, "node": str(node_id), "input": key,
                            "kind": "slot", "default": None, "scale": {"kind": "identity"}})
    return out


# 时长/帧数/帧率只对「能出视频」的工作流有意义。duration_seconds 的别名里有
# `value`（H3 模板的 PrimitiveFloat 就是靠它暴露的），而 PrimitiveInt/INTConstant
# 的 value 也是这个名——图片工作流里随便一个整数常量都会被误认成「时长（秒）」。
# 具体门禁看 standard_vars.json 的 kinds（见 workflow_vars.kind_conflict），
# 这里保留成常量只是为了脚本/文档能按名字引用。
TIME_ONLY_VARS = ("duration_seconds", "total_frames", "fps")
# 同一尺寸的四种说法：一个工作流里最多只该出现一个控件，其余按比例换算。
SIZE_FAMILY = ("aspect_ratio", "megapixels", "width", "height")


def output_kind(workflow: dict) -> str:
    """产物类型 image / video / audio；没有 Save* 节点时是 unknown（不按产物收窄）。"""
    outputs = pick_outputs(workflow if isinstance(workflow, dict) else {})
    return str(((outputs.get("primary") or {}).get("kind")) or "unknown")


def size_family(workflow: dict) -> set:
    """工作流里真实存在（且没被连线）的尺寸类标准变量。"""
    out: set = set()
    for field in collect_fields(workflow or {}):
        node = (workflow or {}).get(field["node"]) or {}
        var_id = workflow_spec.match_var(node, field["input"])
        if var_id in SIZE_FAMILY:
            out.add(var_id)
    return out


def derived_size_vars(kind: str, present) -> set:
    """哪些尺寸变量不该单独出控件——由「画面尺寸 / 比例」统一换算后一起写回。

    为什么必须收一个：一个面板上同时摆「画幅」「清晰度」「宽」「高」四套尺寸，
    用户改其中一套，另外三套原地不动，后端又是显式参数优先，结果必然是
    「选了 1344×768，跑出来还是模板的 976×1728」。

    - 宽高必须成对；只有一个时不敢换算（另一个从哪来只能猜），保持原样；
    - 生图只留一个尺寸控件（对齐主流生图 API 的 size / ratio 字段）；
    - 视频保留「画幅 + 清晰度」（Seedance / Doubao 的 ratio + resolution），
      但「比例 + 自定义宽高」这类模板的宽高同样隐藏，由比例换算。
    """
    present = set(present or ()) & set(SIZE_FAMILY)
    if ("width" in present) != ("height" in present):
        return set()
    if kind == "image":
        return present
    if "aspect_ratio" in present:
        return present & {"width", "height"}
    return set()


def _standard_entry(workflow: dict, var_id: str, item: dict) -> dict:
    """一条开放的标准变量。模板原值记成默认值（应用页据此预填真实值）。"""
    scale = (workflow_spec.duration_scale(workflow, item["node"])
             if var_id == "duration_seconds" else {"kind": "identity"})
    entry = {"var": var_id, "node": item["node"], "input": item["input"], "scale": scale}
    if var_id != "seed":
        entry["default"] = item["value"]
    return entry


def _fallback_slot(klass: str, allowed: set, used: set):
    """素材节点的兜底槽位：input_image 先占，多图依次 ref_image_1..N。"""
    for name in FALLBACK_SLOTS.get(klass, []):
        if name in allowed and name not in used:
            return name
    return None


def _trace_text(workflow: dict, node_id: str, depth: int = 4) -> str:
    """顺着条件连线找文本节点；中间夹着 ConditioningZeroOut / Rebalance 也照样穿过去。"""
    queue = [(str(node_id), 0)]
    seen: set = set()
    while queue:
        current, level = queue.pop(0)
        if current in seen or level > depth:
            continue
        seen.add(current)
        node = workflow.get(current) or {}
        if str(node.get("class_type") or "") in gen_semantic.TEXT_CLASSES:
            # CLIPTextEncode 的 text 可能不是字面量，而是连到上游的文本节点
            # （CR Prompt Text / PrimitiveString…）。停在这里的话，落点会变成
            # 「把整条连线覆盖成一个字符串」的节点，用户改参数时上游文本框还留着旧内容，
            # 排查时两边都对不上。继续往上走，找到真正存字的那一个。
            link = (node.get("inputs") or {}).get(gen_semantic.text_key(node.get("inputs") or {}))
            if isinstance(link, list) and len(link) == 2 and str(link[0]) in workflow:
                queue.append((str(link[0]), level + 1))
                continue
            return current
        for value in (node.get("inputs") or {}).values():
            if isinstance(value, list) and len(value) == 2 and str(value[0]) in workflow:
                queue.append((str(value[0]), level + 1))
    return ""


def text_roles(workflow: dict) -> dict:
    """{(节点, 输入): prompt|negative_prompt}：正负提示词由采样器的连线决定。

    `gen_semantic.scan_nodes` 只认直连（采样器 → 文本节点）；真实模板常在中间夹一层
    ConditioningZeroOut / Conditioning*Rebalance，那样两个 CLIPTextEncode 的输入名都叫
    `text`，光看名字分不出谁是谁，负面提示词会整条消失。这里补一层穿透。
    `scan_nodes` 已经认领的节点不覆盖——提交时的落点以它为准。
    """
    roles: dict[tuple[str, str], str] = {}
    claimed = {(node, name) for node, name in gen_semantic.scan_nodes(workflow).values()}
    for node_id, node in (workflow or {}).items():
        if not isinstance(node, dict):
            continue
        if str(node.get("class_type") or "") not in gen_semantic.SAMPLER_CLASSES:
            continue
        inputs = node.get("inputs") or {}
        for link, var in (("positive", "prompt"), ("negative", "negative_prompt")):
            target = inputs.get(link)
            if not (isinstance(target, list) and len(target) == 2):
                continue
            found = _trace_text(workflow, str(target[0]))
            if not found:
                continue
            text_node = workflow.get(found) or {}
            key = (found, gen_semantic.text_key(text_node.get("inputs") or {}))
            if key in claimed or key in roles:
                continue
            roles[key] = var
    return roles


def decide_fields(workflow: dict, profile_name: str = "libtv") -> dict:
    """逐字段给出处置：open / fixed / hidden（+ 标准变量、素材槽、派生尺寸）。

    导入分类（classify）、设计器建议（param_studio）、导出参数面板共用这一份判定。
    以前三处各写一套，结果「导入后的契约」和「设计器看到的建议」能对不上：图片工作流
    里一个 PrimitiveFloat 的 `value` 被当成「时长（秒）」摆到面板上，两个采样器的
    seed / steps / cfg 也各来一遍——图片模型出现时长，就是这么来的。
    """
    workflow = workflow if isinstance(workflow, dict) else {}
    kind = output_kind(workflow)
    allowed = workflow_vars.exposed(profile_name)
    consumers = link_semantics(workflow)
    derived = derived_size_vars(kind, size_family(workflow))
    # 正/负向提示词只靠输入名（都叫 text）分不出来，得看采样器的正负连线 —— 这一步
    # gen_semantic 已经在做，直接复用它的结论，别再让分类器和设计器各猜一次。
    semantic = {(node, name): var
                for var, (node, name) in gen_semantic.scan_nodes(workflow).items()}
    semantic.update(text_roles(workflow))
    # 同一个「提示词」可能有两个候选节点：一个接在采样器上，一个孤零零留在模板里
    # （mj-krea 就是这种：1064 没人引用，1073 才是正向）。谁先被遍历到就谁赢，
    # 结果用户写什么都被写进没人读的那个节点，出来的永远是模板里那句话。
    # 规则：同名的多个候选里，只保留「被别的节点引用过」的那个，孤立节点降级为固定。
    wired = {str(value[0]) for node in workflow.values()
             if isinstance(node, dict)
             for value in (node.get("inputs") or {}).values()
             if isinstance(value, list) and len(value) == 2 and str(value[0]) in workflow}
    by_var: dict[str, list[tuple[str, str]]] = {}
    for key, var in semantic.items():
        by_var.setdefault(str(var), []).append(key)
    dropped: set[tuple[str, str]] = set()
    for var, keys in by_var.items():
        if var not in ("prompt", "negative_prompt") or len(keys) < 2:
            continue
        kept = [key for key in keys if key[0] in wired]
        if kept and len(kept) < len(keys):
            dropped.update(key for key in keys if key not in kept)
    for key in dropped:
        semantic.pop(key, None)
    used: set = set()
    fields: dict[tuple[str, str], dict] = {}
    field_rows = collect_fields(workflow)
    # 接在链路上的节点先判：同一个变量出现两个候选落点（模板里常留一个没接线的备份）时，
    # 只有接到采样链上的那个该拿到变量，孤立节点保持原值。顺序不稳定会导致“同一份工作流
    # 两次导入绑定到不同节点”这种查不出来的问题。
    field_rows.sort(key=lambda row: 0 if str(row["node"]) in wired else 1)
    for field in field_rows:
        key = (field["node"], field["input"])
        if key in fields:
            continue
        item = {"node": field["node"], "input": field["input"], "value": field["value"],
                "class_type": field["class_type"], "var": "", "slot": False,
                "preset": "", "derived": False, "mode": "hidden", "reason": ""}
        if key in dropped:
            fields[key] = dict(item, mode="fixed",
                               reason="同一个提示词还有接在采样器上的那个节点；这个没接线，保持原值")
            continue
        if field["class_type"] in MEDIA_LOADERS:
            if field["input"] not in ("image", "audio", "file", "video"):
                fields[key] = dict(item, mode="fixed",
                                   reason="素材节点的 UI 辅助字段，不参与生成")
                continue
            # 孤立素材节点不能开槽：模板里常留着几个没接线的 LoadImage（对照组 /
            # 导入残留），它们没有任何下游消费者，写进去的文件名不会被读到。
            # 兜底开成 ref_image_N 会让「参考图」在 UI 上看起来可用、实际被无声丢弃
            # —— KREA2 人物/场景资产流就是这么来的：5 个断线 LoadImage 全被认成
            # 参考槽，连 request 都因为 slot 写法不合法被整段摘掉。
            if str(field["node"]) not in wired:
                fields[key] = dict(item, mode="fixed",
                                   reason="素材节点没有接到任何下游，开成参考槽也不会生效")
                continue
            # 素材槽不做产物门禁：首帧图 / 参考图 / 源视频本来就是跨模态的入参，
            # 视频模型用一个没标语义的 LoadImage 时，input_image 是唯一合理猜测。
            var_id, cnode, cinput = semantic_of(field["node"], workflow, consumers)
            if var_id and var_id in allowed:
                fields[key] = dict(item, mode="open", var=var_id, slot=True,
                                   node=cnode, input=cinput)
                used.add(var_id)
                continue
            slot = _fallback_slot(field["class_type"], allowed, used)
            if slot:
                fields[key] = dict(item, mode="open", var=slot, slot=True)
                used.add(slot)
                continue
        lock, reason = should_lock(field)
        if lock:
            fields[key] = dict(item, mode="fixed", reason=reason)
            continue
        node = workflow.get(field["node"]) or {}
        var_id = str(semantic.get(key) or "") or workflow_spec.match_var(node, field["input"])
        if not var_id:
            hit = workflow_custom.preset_for_input(field["input"], auto_only=True)
            if hit:
                fields[key] = dict(item, mode="open", preset=str(hit.get("id") or ""))
            else:
                fields[key] = dict(item, mode="hidden",
                                   reason="标准变量表达不了；放开会占用自定义配额")
            continue
        why = workflow_vars.kind_conflict(var_id, kind)
        if why:
            fields[key] = dict(item, mode="fixed", var=var_id, reason=why + "，保持模板原值")
            continue
        if var_id in NOT_AUTO_STANDARD:
            fields[key] = dict(item, mode="fixed", var=var_id,
                               reason=f"{var_id} 属采样基线，默认固定；需要可改用 --expose")
            continue
        if var_id in used:
            # 一个工作流里两处都像 seed（基础采样 + 精修采样）：契约 entries 按变量名
            # 索引，同名只能留一个；后出现的降级为固定并写明原因，否则用户以为改了
            # 种子其实只改了一半。
            fields[key] = dict(item, mode="fixed", var=var_id,
                               reason=f"{var_id} 已由其他节点暴露，同名变量只能有一个，保持模板原值")
            continue
        if var_id in derived:
            # 仍在契约里（要能被「画面尺寸」写回），只是不再单独出控件。
            fields[key] = dict(item, mode="open", var=var_id, derived=True,
                               reason="由「画面尺寸 / 比例」统一换算，不单独出控件")
            used.add(var_id)
            continue
        if var_id not in allowed:
            fields[key] = dict(item, mode="fixed", var=var_id,
                               reason=f"{var_id} 不在开放面 {profile_name} 内，保持模板原值")
            continue
        used.add(var_id)
        fields[key] = dict(item, mode="open", var=var_id)
    return {"kind": kind, "profile": profile_name, "fields": fields, "derived": derived}


def classify(workflow: dict, profile_name: str = "libtv") -> dict:
    """分三层。profile_name 决定"哪些标准变量允许暴露"（开放面）。"""
    workflow = workflow if isinstance(workflow, dict) else {}
    decision = decide_fields(workflow, profile_name)
    quota = int(workflow_vars.profile(profile_name).get("custom_quota")
                or workflow_custom.DEFAULT_QUOTA)
    locked, standard, pool = [], [], []
    used_vars = {row["var"] for row in decision["fields"].values()
                 if row["mode"] == "open" and row["var"] and not row["slot"]}
    for row in decision["fields"].values():
        if row["mode"] == "open" and row["slot"]:
            standard.append({"var": row["var"], "node": row["node"], "input": row["input"],
                             "kind": "slot", "default": row["value"],
                             "scale": {"kind": "identity"}})
        elif row["mode"] == "open" and row["var"]:
            standard.append(_standard_entry(workflow, row["var"], row))
        elif row["mode"] == "open":
            pool.append({"node": row["node"], "input": row["input"], "value": row["value"],
                         "class_type": row["class_type"], "preset": row["preset"]})
        else:
            locked.append({"node": row["node"], "input": row["input"], "value": row["value"],
                           "reason": row["reason"] or "保持模板原值"})
    standard.extend(autogrow_entries(workflow, {(s["node"], s["input"]) for s in standard},
                                     used_vars))
    pool.sort(key=lambda f: -importance_of(f["input"]))
    custom = []
    for field in pool:
        hit = workflow_custom.preset_for_input(field["input"], auto_only=True)
        if not hit or len(custom) >= quota:
            locked.append({"node": field["node"], "input": field["input"], "value": field["value"],
                           "reason": f"custom_params.json 无对应预设（或超出配额 {quota}），保持模板原值"})
            continue
        item = workflow_custom.from_preset(hit["id"], field["node"], field["input"], field["value"])
        if any(existing["id"] == item["id"] for existing in custom):
            # 同一预设复用到多个节点：id 加节点号保唯一，label 加括号说明让用户分得清
            # 是哪一路（否则面板上两行都写「LoRA 强度」，谁也不知道改的是哪一层）。
            item["id"] = f"{item['id']}_{field['node']}"[:32]
            item["label"] = f"{item['label']}（节点 {field['node']}）"[:40]
            item["note"] = (str(item.get("note") or "") + f" 节点 {field['node']}").strip()
        custom.append(item)
    return {"locked": locked, "standard": standard, "custom": custom, "pool": pool}


def var_rank(var_id: str) -> tuple:
    """按字典里的分组排序，契约的可读性与 diff 稳定性都靠它。"""
    defn = workflow_vars.workflow_vars().get(var_id) or {}
    group = str(defn.get("group") or "other")
    rank = GROUP_ORDER.index(group) if group in GROUP_ORDER else len(GROUP_ORDER)
    return rank, var_id
