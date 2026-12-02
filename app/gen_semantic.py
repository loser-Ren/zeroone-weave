# -*- coding: utf-8 -*-
"""无契约本地工作流：把语义参数翻译成节点补丁（明确扫描，不猜节点号）。

为什么需要它
------------
画布的宽接口提交的是节点补丁，例如 Krea2 文生图：

    params = {"1": {"text": "一只白色的猫"}, "3": {"width": 576, "height": 1024},
              "4": {"seed": 3484102030, "steps": 8}}

模型应用页 / 外部脚本走窄接口，提交的是语义名：

    prompt / seed / steps / resolution

有 `.config.json` 的工作流由 `workflow_spec` 负责编译，无需本模块。但仓库里还有一批
老模板（IMG-Krea2-t2i、IMG-Qwen21-t2i 等）没有契约，窄接口以前把语义名**整个塞进
params 当节点补丁**：ComfyUI 找不到 "prompt"/"seed" 这些节点号，静默忽略，于是任务
"成功"出片，却一直用模板默认提示词、默认种子、默认步数 —— 用户完全看不出参数没生效。

红线：节点号只从工作流 JSON 自身按 class_type 与连线扫出来（KSampler 的 positive /
negative 链接决定哪个 CLIPTextEncode 是正向），不写死 "1"/"4"，也不做名字模糊匹配。
扫不到对应节点时明确报错，不静默吞参数。
"""
from __future__ import annotations

import json
from functools import lru_cache
from typing import Any, Optional

from . import config

# 只有这些名字按语义翻译；其余键（含 "3": {...} 这类节点补丁）原样保留。
# width/height/batch_size/guidance_strength 属于「输入名与标准变量逐字相同」的一类，
# 由下面的唯一匹配认领；认不到时也要报错，不能当节点号静默塞进去。
SEMANTIC_NAMES = ("prompt", "negative_prompt", "seed", "steps", "cfg", "denoise",
                  "width", "height", "batch_size", "guidance_strength")
SAMPLER_CLASSES = ("KSampler", "KSamplerAdvanced")
TEXT_CLASSES = ("CLIPTextEncode", "PrimitiveStringMultiline", "PrimitiveString",
                "CR Prompt Text", "Text Multiline")
# 文本节点存正文的输入名不一样：CLIP 系是 text，Primitive 系是 value，Comfyroll 是 prompt
TEXT_KEYS = ("text", "value", "prompt")
# 名字 → 允许认领的节点类关键词（空 = 不限类，靠「全图唯一」兜底）。
# 限定类关键词是为了不让 ImageScale 的 width/height 冒充生成尺寸。
# 关键词是子串匹配：EmptyLatentImage / EmptySD3LatentImage / EmptySdxlLatentImage
# 三种 latent 占位节点都要认（"EmptyLatent" 认不到后两个），且都不会撞上 LatentUpscale。
UNIQUE_INPUTS = {
    "width": ("EmptyLatent", "SD3Latent", "SdxlLatent"),
    "height": ("EmptyLatent", "SD3Latent", "SdxlLatent"),
    "batch_size": ("EmptyLatent", "SD3Latent", "SdxlLatent"),
    # 采样参数在非 KSampler 的执行节点上（LongCatVoiceCloneTTS 这类）也要认：
    # 采样器扫描没命中时，全图唯一同名输入就是它。
    "seed": (),
    "steps": (),
    "cfg": (),
    "denoise": (),
    "guidance_strength": (),
}


class SemanticError(ValueError):
    """工作流里找不到某个语义参数对应的节点。"""


def _text_key(inputs: dict) -> str:
    """文本节点里真正存正文的输入名（CLIP=text / Primitive=value / Comfyroll=prompt）。"""
    for name in TEXT_KEYS:
        if name in inputs and not isinstance(inputs[name], (list, tuple)):
            return name
    return "text"


def text_key(node_inputs: dict) -> str:
    """文本节点存正文的输入名（公开别名：分类器也要按同一个名字认领）。"""
    return _text_key(node_inputs)


def _linked(node_inputs: dict, key: str) -> str:
    """ComfyUI 的连线写法 ["1", 0] → 节点号 "1"。"""
    link = node_inputs.get(key)
    if isinstance(link, (list, tuple)) and link and isinstance(link[0], (str, int)):
        return str(link[0])
    return ""


def scan_nodes(data: dict) -> dict[str, tuple[str, str]]:
    """直接扫一份 API 格式节点图，返回 {语义名: (节点号, 输入名)}。

    与 `scan()` 共用同一套判定：导出侧的来源可能是画布内嵌图或刚导入的临时文件，
    没有可用的模板路径，只能按节点图本身来认，避免「导出时参数假生效」。
    """
    if not isinstance(data, dict):
        return {}
    mapping: dict[str, tuple[str, str]] = {}
    sampler_id = ""
    for node_id, node in data.items():
        if isinstance(node, dict) and str(node.get("class_type") or "") in SAMPLER_CLASSES:
            sampler_id, sampler = str(node_id), node
            inputs = sampler.get("inputs") or {}
            for name in ("seed", "steps", "cfg", "denoise"):
                if name in inputs:
                    mapping[name] = (sampler_id, name)
            for link_key, var in (("positive", "prompt"), ("negative", "negative_prompt")):
                target = _linked(inputs, link_key)
                target_node = data.get(target)
                if (isinstance(target_node, dict)
                        and str(target_node.get("class_type") or "") in TEXT_CLASSES):
                    key = _text_key(target_node.get("inputs") or {})
                    mapping[var] = (target, key)
            break

    if "prompt" not in mapping:
        # 没有采样器（或采样器没连 positive）时退化为第一个文本节点，但绝不把负向
        # 文本节点当正向：先看有没有明确标成负向的连线，再看节点里的负面关键词。
        negative_ids = {mapping["negative_prompt"][0]} if "negative_prompt" in mapping else set()
        for node_id, node in data.items():
            if not isinstance(node, dict) or str(node_id) in negative_ids:
                continue
            if str(node.get("class_type") or "") not in TEXT_CLASSES:
                continue
            inputs = node.get("inputs") or {}
            key = _text_key(inputs)
            mapping["prompt"] = (str(node_id), key)
            break
    _fill_unique(data, mapping)
    return mapping


def _fill_unique(data: dict, mapping: dict[str, tuple[str, str]]) -> None:
    """认领「输入名就是标准变量名」的参数（TTS 的 guidance_strength、EmptyLatent 的宽高）。

    只在全图恰好一个节点有这个输入时才认领：多个候选说明模板里有多处同名输入，
    谁是真正生效的那一个无法从结构上判定，这时宁可报错让契约来解决，也不猜。
    """
    for name, hints in UNIQUE_INPUTS.items():
        if name in mapping:
            continue
        hits: list[tuple[str, str]] = []
        for node_id, node in data.items():
            if not isinstance(node, dict):
                continue
            cls = str(node.get("class_type") or "")
            if hints and not any(hint in cls for hint in hints):
                continue
            value = (node.get("inputs") or {}).get(name)
            if value is None or isinstance(value, (list, tuple)):
                continue   # 没有这个输入，或是连线（由上游节点决定）
            hits.append((str(node_id), name))
        if len(hits) == 1:
            mapping[name] = hits[0]


@lru_cache(maxsize=64)
def scan(workflow: str) -> dict[str, tuple[str, str]]:
    """按模板路径扫描（带缓存）；模板缺失/损坏时返回空表。"""
    if not workflow:
        return {}
    try:
        from .workflows import path_of

        with open(path_of(workflow), "r", encoding="utf-8") as handle:
            data = json.load(handle) or {}
    except Exception:  # noqa: BLE001 - 契约/模板缺失不该让目录或提交 500
        return {}
    return scan_nodes(data)


def has_prompt(workflow: str) -> bool:
    """目录补声明用：这个模板确实有可写的正向提示词节点。"""
    return "prompt" in scan(workflow)


def expand(workflow: str, params: dict, prompt: str = "") -> dict:
    """把语义参数与顶层提示词合并进节点补丁，返回可直接交给 ComfyUI 的 params。

    `prompt` 取顶层 payload.prompt；显式写在 params 里的 prompt 也兼容（归一化前）。
    """
    mapping = scan(workflow)
    incoming = dict(params or {})
    text = str(prompt or incoming.pop("prompt", "") or "").strip()
    out: dict[str, Any] = {}

    def put(node: str, key: str, value: Any) -> None:
        slot = out.get(node)
        if not isinstance(slot, dict):
            slot = {}
            out[node] = slot
        slot[key] = value

    for name, value in incoming.items():
        target = mapping.get(str(name))
        if target:
            put(target[0], target[1], value)
        else:
            if str(name) in SEMANTIC_NAMES:
                raise SemanticError(
                    f"工作流 {workflow} 里找不到 {name} 对应的节点，参数无法生效")
            out[str(name)] = value   # 节点号补丁（含 resolution 展开出的 "3"）

    if text:
        if "prompt" not in mapping:
            raise SemanticError(f"工作流 {workflow} 里找不到正向提示词节点，提示词无法生效")
        put(*mapping["prompt"], text)  # type: ignore[misc]
    return out
