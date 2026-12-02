# -*- coding: utf-8 -*-
"""H3 模型登记表：内置基线（gen_catalog）+ `data/h3_models.json` 覆盖。

登记纪律（对应规划 §3.3）：
  * 条目必须能同时找到 workflow 与 contract，否则不进目录（宁缺勿错）；
  * `pinned.lint/typecheck` 只是留档位，这里不跑体检脚本（导入期才跑，见规划 P5）；
  * 契约里没暴露的变量不许传——`exposed()` 从契约文件读，别按模板文件名猜。
"""
from __future__ import annotations

import json
from typing import Optional

from .. import config, diag, gen_catalog


def _read_json(path) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError) as exc:
        diag.note("h3_catalog.read", exc, str(path))
        return {}


def _valid(model: dict) -> bool:
    workflow = str(model.get("workflow") or "")
    contract = str(model.get("contract") or "")
    if not workflow:
        return False
    if not (config.WORKFLOW_DIR / workflow).is_file():
        diag.note("h3_catalog.workflow_missing", None, workflow)
        return False
    if contract and not (config.WORKFLOW_DIR / contract).is_file():
        diag.note("h3_catalog.contract_missing", None, contract)
        return False
    return True


def models() -> list[dict]:
    rows = []
    for model in gen_catalog.h3_models():
        if _valid(model):
            rows.append(model)
    return rows


def get(model_id: str) -> Optional[dict]:
    wanted = str(model_id or "").strip()
    for model in models():
        if model.get("id") == wanted:
            return model
    return None


def default() -> Optional[dict]:
    return gen_catalog.default_model("video-h3")


def exposed(model: dict) -> set[str]:
    """契约里 standard 层暴露的变量名（含 ref_* 槽位）。读文件而不是猜。"""
    contract = str(model.get("contract") or "")
    if not contract:
        return set()
    raw = _read_json(config.WORKFLOW_DIR / contract)
    names = set()
    for entry in raw.get("standard") or []:
        if isinstance(entry, dict) and entry.get("var"):
            names.add(str(entry["var"]))
    for entry in raw.get("custom") or []:
        if isinstance(entry, dict) and entry.get("var"):
            names.add(str(entry["var"]))
    return names


def capabilities(model: dict) -> dict:
    caps = model.get("capabilities")
    return caps if isinstance(caps, dict) else {}


def limits(model: dict) -> dict:
    slots = capabilities(model).get("ref_slots") or {}
    return {
        "image": int(slots.get("image") or 0),
        "video": int(slots.get("video") or 0),
        "audio": int(slots.get("audio") or 0),
    }
