# -*- coding: utf-8 -*-
# hardcode-audit: data-layer —— 协议/分类/变量表本身是数据，审计跳过
"""AI 应用的出入参契约：插件把工作流封装成应用时公开声明的接口。

画布统一从「AI 应用」调用，所以应用必须自己说清楚：产出什么、需要哪些入参、
哪些是它自带的可调项（LoRA / 采样器 / 自定义控件）。主程序不猜、不硬编码，
只按这份声明渲染控件并把值送回执行器。

声明放在插件包的 `config/apps/*.json`，经 `apps.import` 显式引入后写入模型目录：
  - `app.inputs` 是给应用页 / 画布读的公开出入参清单；
  - `app.outputs` 是产物类型；
  - 其中可直接渲染的控件同时进 `params`（与 workflow_import.parameter_decls 同形），
    `prompt` 由 gen_api 补、`resolution` 由 gen_resolutions 挂、素材类走 inputs.slots，
    这里不重复声明，避免两套控件互相覆盖。
"""
from __future__ import annotations

from typing import Any

KINDS = ("image", "video", "audio")
MAX_INPUTS = 24
MAX_LORAS = 8
MAX_EXTRA = 20
PARAM_TYPES = ("text", "select", "number", "switch", "media")

# key -> (显示名, 控件类型, 选项, 是否必填)
INPUT_SPEC: dict[str, tuple] = {
    "prompt": ("正向提示词", "text", None, True),
    "negative_prompt": ("反向提示词", "text", None, False),
    "orientation": ("横版 / 竖版", "select", ["横版", "竖版", "方形"], False),
    "aspect_ratio": ("画面比例", "select",
                     ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"], False),
    "resolution": ("分辨率", "select",
                   ["1024x1024", "1344x768", "768x1344", "1536x864", "864x1536"], False),
    "seed": ("随机种子", "number", None, False),
    "duration_seconds": ("时长（秒）", "number", None, False),
    "fps": ("帧率", "number", None, False),
    "batch_size": ("出图数量", "number", None, False),
    "lora": ("LoRA 风格", "select", None, False),
    "ref_image": ("参考图", "media", None, False),
    "ref_video": ("参考视频", "media", None, False),
    "ref_audio": ("参考音频", "media", None, False),
    "audio": ("配音 / 音频", "media", None, False),
}

DEFAULT_INPUTS: dict[str, list[str]] = {
    "image": ["prompt", "negative_prompt", "orientation", "aspect_ratio",
              "resolution", "seed", "ref_image", "lora"],
    "video": ["prompt", "negative_prompt", "orientation", "aspect_ratio",
              "resolution", "duration_seconds", "fps", "seed", "ref_image",
              "ref_video", "audio", "lora"],
    "audio": ["prompt", "duration_seconds", "seed", "ref_audio"],
}

# 主程序已经负责的字段：不进 params，避免与设计器 / 分辨率 / 素材槽打架
RESERVED = frozenset({"prompt", "resolution", "ref_image", "ref_video",
                      "ref_audio", "audio", "lora"})


class SchemaError(ValueError):
    """契约写错了；消息要能直接给插件作者在界面上看懂。"""


def _text(value: Any, limit: int = 60) -> str:
    return str(value or "").strip()[:limit]


def _inputs(kind: str, raw: Any) -> list[dict]:
    keys = DEFAULT_INPUTS[kind] if raw is None else raw
    if not isinstance(keys, list) or len(keys) > MAX_INPUTS:
        raise SchemaError("inputs 必须是数组，最多 %d 项" % MAX_INPUTS)
    out: list[dict] = []
    for item in keys:
        if isinstance(item, dict):
            key = _text(item.get("key"), 40)
            spec = INPUT_SPEC.get(key)
            if not spec:
                raise SchemaError("未知的入参 %s" % key)
            label, typ, options, required = spec
            out.append({"key": key, "label": _text(item.get("label")) or label,
                        "type": typ, "options": options, "required": bool(required)})
            continue
        key = _text(item, 40)
        if key not in INPUT_SPEC:
            raise SchemaError("未知的入参 %s" % key)
        label, typ, options, required = INPUT_SPEC[key]
        out.append({"key": key, "label": label, "type": typ,
                    "options": options, "required": bool(required)})
    return out


def _loras(raw: Any) -> list[dict]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_LORAS:
        raise SchemaError("loras 必须是数组，最多 %d 项" % MAX_LORAS)
    out = []
    for item in raw:
        if not isinstance(item, dict):
            raise SchemaError("每条 lora 要是对象")
        name = _text(item.get("name"), 60)
        if not name:
            raise SchemaError("lora 缺 name")
        strength = item.get("strength", 0.8)
        try:
            strength = max(0.0, min(2.0, float(strength)))
        except (TypeError, ValueError) as exc:
            raise SchemaError("lora strength 要是数字") from exc
        out.append({"name": name, "strength": strength})
    return out


def _extra(raw: Any) -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(raw) > MAX_EXTRA:
        raise SchemaError("params 必须是对象，最多 %d 项" % MAX_EXTRA)
    out = {}
    for key, decl in raw.items():
        name = _text(key, 40)
        if not name or name in RESERVED or name in INPUT_SPEC:
            raise SchemaError("自带参数 %s 与标准入参重名" % name)
        if not isinstance(decl, dict) or str(decl.get("type")) not in PARAM_TYPES:
            raise SchemaError("自带参数 %s 的 type 要是 text/select/number/switch" % name)
        row = {k: v for k, v in decl.items()
               if k in ("type", "label", "options", "default", "min", "max", "step", "hint")}
        row["label"] = _text(row.get("label")) or name
        out[name] = row
    return out


def normalize(decl: Any) -> dict:
    """校验并归一化插件声明，产出可写进模型目录的 `app` 元数据。"""
    if decl is None:
        return {}
    if not isinstance(decl, dict):
        raise SchemaError("应用契约必须是 JSON 对象")
    kind = str(decl.get("output_kind") or "image").strip().lower()
    if kind not in KINDS:
        raise SchemaError("output_kind 只能是 image / video / audio")
    inputs = _inputs(kind, decl.get("inputs"))
    loras = _loras(decl.get("loras"))
    extra = _extra(decl.get("params"))
    return {
        "label": _text(decl.get("label")) or "未命名应用",
        "output_kind": kind,
        "inputs": inputs,
        "outputs": [{"key": "result", "kind": kind}],
        "loras": loras,
        "params": extra,
    }


def catalog_patch(app: dict) -> dict:
    """把归一化契约转成模型目录的补丁（app 元数据 + 可渲染控件）。"""
    if not app:
        return {}
    params: dict[str, dict] = dict(app.get("params") or {})
    for item in app.get("inputs") or []:
        key = str(item.get("key") or "")
        if key in RESERVED or key == "prompt":
            continue
        row: dict[str, Any] = {"type": item.get("type") or "text",
                               "label": item.get("label") or key}
        if item.get("options"):
            row["options"] = list(item["options"])
        params[key] = row
    loras = app.get("loras") or []
    if loras:
        params["lora"] = {"type": "select", "label": "LoRA 风格",
                          "options": [row["name"] for row in loras]}
    return {"app": {k: v for k, v in app.items() if k != "params"},
            "params": params}
