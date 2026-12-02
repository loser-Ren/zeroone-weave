# -*- coding: utf-8 -*-
"""窄接口 → 任务请求：H3 模型的一条请求在这里被组装出来。

输入（画布/外部脚本）：
    {model_id, prompt, params{duration_seconds, aspect_ratio, megapixels, seed},
     refs{images, videos, audios, drive_audio, context_video}, snapshot}

输出（交给 tasks.submit 的旧格式，两条通道共用同一条队列）：
    {workflow_json, vars{...}, params{}, prompt, type:"minimax-h3", model_id, snapshot}

为什么不直接把参数写成节点补丁：节点号会随模板变。契约（.config.json）已经声明了
`prompt → 138.value`、`duration_seconds → 132.value` 这类映射，走 `vars` 通道
由 `workflow_spec` 统一编译，模板升级时引擎不用改。
"""
from __future__ import annotations

from typing import Any, Optional

from .. import prompt_refs, workflow_spec
from . import catalog, refs, seed, timing

# 契约里没声明就说明模板不支持；这几个字段是「用户传了就一定要生效」的
SCALAR_VARS = ("prompt", "duration_seconds", "aspect_ratio", "megapixels", "seed")


class EngineError(ValueError):
    """请求不合法（参数/能力/素材）。路由层统一转 400。"""


def _check_scalar(name: str, value: Any, exposed: set[str]) -> None:
    if exposed and name not in exposed:
        raise EngineError(f"模板没有暴露参数 {name}；可用：{', '.join(sorted(exposed))}")


def build(model_id: str, payload: Optional[dict] = None) -> dict:
    payload = payload or {}
    model = catalog.get(model_id)
    if not model:
        raise EngineError(f"未知的 H3 模型：{model_id}")
    exposed = catalog.exposed(model)

    # 画布/脚本可能写的是 libtv 的 {{Mixed N}}，提交前统一成 H3 的 <Picture N>；
    # payload.ref_convert 显式 False（画布开关关掉）时原文原样提交。
    raw_prompt = str(payload.get("prompt") or "").strip()
    prompt = raw_prompt if payload.get("ref_convert") is False else prompt_refs.normalize(raw_prompt)
    if not prompt:
        raise EngineError("提示词是空的")

    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
    variables: dict[str, Any] = {}
    _check_scalar("prompt", prompt, exposed)
    variables["prompt"] = prompt

    if "duration_seconds" in params and params["duration_seconds"] not in (None, ""):
        try:
            seconds = timing.validate(params["duration_seconds"])
        except ValueError as exc:
            raise EngineError(str(exc)) from exc
        _check_scalar("duration_seconds", seconds, exposed)
        variables["duration_seconds"] = seconds
    if params.get("aspect_ratio"):
        _check_scalar("aspect_ratio", params["aspect_ratio"], exposed)
        variables["aspect_ratio"] = str(params["aspect_ratio"])
    if params.get("megapixels") not in (None, ""):
        try:
            megapixels = float(params["megapixels"])
        except (TypeError, ValueError) as exc:
            raise EngineError(f"megapixels 必须是数字：{params['megapixels']!r}") from exc
        if not (0.3 <= megapixels <= 2.0):
            raise EngineError("megapixels 要在 0.3-2.0 之间")
        _check_scalar("megapixels", megapixels, exposed)
        variables["megapixels"] = megapixels

    maximum = 4294967295
    resolved_seed = seed.resolve(params.get("seed"), maximum=maximum)
    if "seed" in exposed:
        variables["seed"] = resolved_seed

    try:
        collected = refs.collect(payload.get("refs") or {}, model)
    except refs.RefError as exc:
        raise EngineError(str(exc)) from exc
    ref_vars = refs.vars_of(collected, model)
    for name, value in ref_vars.items():
        if exposed and name not in exposed:
            raise EngineError(f"模板没有暴露素材槽 {name}")
        variables[name] = value

    # 时长做一次换算留档：真正提交的是秒（契约负责映射），帧网格只用于回报与校验
    frame_note = {}
    if "duration_seconds" in variables:
        frame_note = timing.describe(variables["duration_seconds"])

    return {
        "workflow_json": model.get("workflow") or "",
        "vars": variables,
        "params": {},
        "prompt": prompt,
        "type": "minimax-h3",
        "provider": "h3",
        "model_id": model.get("id") or model_id,
        "seed": resolved_seed,
        "frames": frame_note,
        "snapshot": payload.get("snapshot") if isinstance(payload.get("snapshot"), dict) else {},
        "client_id": str(payload.get("client_id") or ""),
    }


def describe(model_id: str) -> dict:
    """给 `/api/gen/models` 附加的能力摘要（前端据此显隐控件，不再按文件名猜）。"""
    model = catalog.get(model_id)
    if not model:
        raise EngineError(f"未知的 H3 模型：{model_id}")
    caps = catalog.capabilities(model)
    return {
        "model_id": model.get("id"),
        "workflow": model.get("workflow"),
        "contract": model.get("contract"),
        "capabilities": caps,
        "limits": catalog.limits(model),
        "exposed": sorted(catalog.exposed(model)),
        "duration": {key: value for key, value in {
            "min_seconds": timing.MIN_SECONDS,
            "max_seconds": timing.MAX_SECONDS,
            "grid": f"{timing.GRID}k+{timing.FRAME_BASE}",
        }.items()},
    }


def contract_summary(model_id: str) -> dict:
    """契约摘要（哪些参数固定 / 可传），供 /api/gen/models?detail=1 使用。"""
    model = catalog.get(model_id)
    if not model:
        raise EngineError(f"未知的 H3 模型：{model_id}")
    name = str(model.get("workflow") or "")
    try:
        spec = workflow_spec.load(name)
    except Exception as exc:  # noqa: BLE001 - 契约坏了只影响摘要，不让目录 500
        return {"error": str(exc)[:200]}
    return workflow_spec.describe(spec)
