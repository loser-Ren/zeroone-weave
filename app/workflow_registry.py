# -*- coding: utf-8 -*-
# hardcode-audit: data-layer —— 本文件就是那份数据（目录/档位/绑定表），审计跳过
"""内置工作流能力矩阵：按「能力槽位」组织模板，可切默认 / 加自定义 / 恢复内置。

按「渠道 × 9 大能力槽位」组织设置页，服务端保持
单一事实源（不把工作流 JSON 打进前端包，也不把配置放浏览器本地）：

  - 内置清单来自 `gen_catalog.CATALOG`，随代码走，只加不删（pinned 红线不变）
  - **用户导入的工作流也能转内置**：它们本来就在 `gen_catalog.models()` 里
    （`custom/` 前缀 + `capabilities.imported` + `workflows/imported/*.json`），
    之前被 `_slot_of` 的固定前缀规则过滤掉了。现在按 kind / mode / 契约推断槽位，
    让它们以「已接入」身份进入能力矩阵；`promote` 可把某条 Pin 成「系统内置」
    （写进 data/workflow_registry.json 的 promoted，升级只补不覆盖、恢复内置不误删）。
  - 用户改动只落 `data/workflow_registry.json`：defaults / custom / hidden / promoted
  - 合并规则：升级时**只补新增内置项**，绝不覆盖自定义项或用户选中的默认
  - `default_model(kind)` 优先读注册表，读不到再回退到目录里的 `default` 标记

包内不存工作流正文，只存 `workflows/` 下的相对路径，文件大小现算。
"""
from __future__ import annotations

import json
import os
import tempfile
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException

from . import config

REGISTRY_VERSION = 1
FEATURE = "workflow-registry"
FILE_NAME = "workflow_registry.json"
EXPORT_FORMAT = "libtvs-workflow-registry"

# kind 用于把槽位默认接回 gen_catalog.default_model(kind)；空串表示暂无对应模型目录类型
SLOTS: list[dict] = [
    {"id": "omniVideo", "name": "全能参考视频工作流 (Video / Omni)", "group": "core",
     "kind": "video-h3", "desc": "画布写提示词 + 挂参考图/视频/音频生成视频时调用"},
    {"id": "frameVideo", "name": "首尾帧 / 接续视频工作流 (Frame Video)", "group": "core",
     "kind": "", "desc": "段间接续、尾帧钉 latent 时调用"},
    {"id": "t2i", "name": "文生图工作流 (T2I)", "group": "core",
     "kind": "image", "desc": "画布写文字生成图片时调用"},
    {"id": "i2i", "name": "参考图生图 / 单图编辑 (I2I)", "group": "core",
     "kind": "", "desc": "画布挂参考图做风格参考或单图编辑时调用"},
    {"id": "text", "name": "文本生成 / 反推工作流 (LLM)", "group": "core",
     "kind": "", "desc": "画布写文本生成或从图片反推提示词时调用"},
    {"id": "audio", "name": "音乐与音频工作流 (Audio)", "group": "core",
     "kind": "audio", "desc": "音色克隆 / 音乐生成时调用"},
    {"id": "inpaint", "name": "局部编辑工作流 (Inpaint)", "group": "tool",
     "kind": "", "desc": "画布涂抹遮罩重绘时调用"},
    {"id": "lipsync", "name": "口型贴轨工作流 (Lipsync)", "group": "tool",
     "kind": "", "desc": "唱段 / 对白对口型时调用"},
    {"id": "upscale", "name": "高清放大工作流 (Upscale)", "group": "tool",
     "kind": "upscale", "desc": "图片 / 视频放大时调用"},
    {"id": "faceRefine", "name": "视频人脸修复 (Face Refine)", "group": "tool",
     "kind": "", "desc": "基于角色参考图做视频人脸/小脸追踪精修时调用"},
    {"id": "depthVideo", "name": "深度视频提取 (Depth Video)", "group": "tool",
     "kind": "", "desc": "提取视频连续时序深度时调用"},
]
SLOT_IDS = {item["id"] for item in SLOTS}
GROUPS = [
    {"id": "core", "name": "核心生成工作流（生图 / 生视频 / 文本 / 音频）"},
    {"id": "tool", "name": "工具增强工作流（局部编辑 / 放大 / 口型）"},
]

router = APIRouter()

# 目录里成型、但统一生成目录尚未收录的模板：按能力槽位补进内置清单。
# 只挑有明确用途的少数几条，其余 200+ 份仍走「添加自定义工作流」下拉。
# 随代码分发的模板一条不留：registry 的内置清单完全来自生成目录（上传即内置）。
# 以前这里 pin 了 6 条 canvas/ 模板，其中 3 条的文件根本不在仓库里，是悬空引用。
EXTRA_BUILTIN: list[dict] = []


def _blank() -> dict:
    return {"version": REGISTRY_VERSION, "defaults": {}, "custom": [],
            "hidden": [], "promoted": []}


def _file() -> Path:
    return Path(config.DATA_DIR) / FILE_NAME


def _read() -> dict:
    path = _file()
    if not path.is_file():
        return _blank()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return _blank()
    if not isinstance(raw, dict):
        return _blank()
    defaults = raw.get("defaults")
    custom = raw.get("custom")
    hidden = raw.get("hidden")
    promoted = raw.get("promoted")
    return {
        "version": REGISTRY_VERSION,
        "defaults": {str(k): str(v) for k, v in defaults.items()}
        if isinstance(defaults, dict) else {},
        "custom": [dict(item) for item in custom
                   if isinstance(item, dict) and str(item.get("id") or "")
                   and str(item.get("slot") or "") in SLOT_IDS]
        if isinstance(custom, list) else [],
        "hidden": [str(item) for item in hidden if item] if isinstance(hidden, list) else [],
        "promoted": [str(item) for item in promoted if item] if isinstance(promoted, list) else [],
    }


def _write(state: dict) -> None:
    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="workflow_registry_", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise


def _workflow_path(source: str) -> Path | None:
    rel = str(source or "").strip().replace("\\", "/")
    if not rel or rel.startswith("/") or ".." in rel.split("/") or not rel.endswith(".json"):
        return None
    if rel.endswith(".config.json"):
        return None
    parts = rel.split("/")
    if any(part.startswith(("_", ".")) for part in parts):
        return None          # _spec / .backup 等内部目录不参与登记
    root = Path(config.WORKFLOW_DIR).resolve()
    path = (root / rel).resolve()
    if root not in path.parents:
        return None
    return path


def _size(source: str) -> int:
    path = _workflow_path(source)
    try:
        return path.stat().st_size if path and path.is_file() else 0
    except OSError:
        return 0


def _describe_size(size: int) -> str:
    return f"{size}B" if size < 1024 else f"{size / 1024:.1f}KB"


def _slot_of(row: dict) -> str:
    """把目录条目映射到一个能力槽位。规则按「特殊能力 → 前缀 → 文件名」逐级收窄。

    用户导入的模型 id 是 `custom/<slug>`（没有 img/ / h3/ 前缀），不能靠前缀归类：
    按契约里的 kind / mode / capabilities 推断，让上传的工作流也能进入能力矩阵。
    """
    mid = str(row.get("id") or "").lower()
    wf = str(row.get("workflow") or "").lower()
    label = str(row.get("label") or "")
    caps = row.get("capabilities") or {}
    # 云端 API 模型（模型接入登记的厂商 / kling-* 等）没有本地工作流文件，不进本地能力矩阵
    provider = str(row.get("provider") or "").lower()
    if not wf and provider not in ("", "comfy-local", "h3"):
        return ""
    # runninghub 是历史值：旧画布上还绑着这类模型，照样不进本地矩阵
    if provider in ("runninghub", "cloud", "api"):
        return ""
    if caps.get("lipsync") or "lipsync" in wf or "口型" in label:
        return "lipsync"
    if caps.get("anchor") or "anchor" in wf or "接续" in label:
        return "frameVideo"
    if "upscale" in wf or "放大" in label or str(row.get("kind") or "") == "upscale":
        return "upscale"
    if "inpaint" in wf or "mask" in wf or "outpaint" in wf:
        return "inpaint"
    if mid.startswith("audio/") or str(row.get("kind") or "") == "audio" \
            or str(row.get("mode") or "") == "audio":
        return "audio"
    # 以下按前缀的内置规则保持不变
    if mid.startswith("up/"):
        return "upscale"
    if mid.startswith("img/") and ("edit" in mid or "wf-02" in wf or "qwen21-edit" in mid):
        return "i2i"
    if mid.startswith("img/"):
        return "t2i"
    if mid.startswith("h3/") or str(row.get("kind") or "") == "video-h3":
        return "omniVideo"
    # 导入/未识别条目：用输出模态兜底，别再静默丢掉
    if str(row.get("kind") or "") == "image" or str(row.get("mode") or "") == "image":
        return "i2i" if ("edit" in mid or "参考" in label or "edit" in wf) else "t2i"
    if str(row.get("kind") or "") in ("video-generic", "video-h3") or \
            str(row.get("mode") or "") == "video":
        return "omniVideo"
    if str(row.get("mode") or "") == "text":
        return "text"
    return ""


def builtin_items(state: dict | None = None) -> list[dict]:
    """能力矩阵候选 = 统一生成目录里的条目（含 data/gen_catalog.json 的追加/覆盖）。

    每条带 `origin`：
      - `builtin`  随代码分发的出厂内置（蓝标「系统内置」）
      - `imported` 用户上传/导入的工作流（`custom/` 前缀，琥珀标「已接入」）
      - `custom`   从 workflows/ 手工登记（下面 state["custom"] 里另算）
    被 `promote` Pin 过的导入条目标 `origin=builtin`，但保留 `promoted=True`，
    这样「恢复出厂」只摘 Pin、不删用户文件；升级只补新增项、不覆盖。
    `params` 是该模型自己开放的契约参数名列表，画布提示词面板按它动态渲染表单。
    """
    from . import gen_catalog  # 延迟导入：gen_catalog.default_model 会反向调本模块
    promoted = set((state or _read())["promoted"])
    out: list[dict] = []
    for row in gen_catalog.models():
        slot = _slot_of(row)
        if not slot:
            continue
        source = str(row.get("workflow") or "")
        mid = str(row.get("id") or "")
        is_imported = mid.startswith("custom/") or bool(
            (row.get("capabilities") or {}).get("imported")) or source.startswith("imported/")
        out.append({
            "id": mid,
            "slot": slot,
            "name": str(row.get("label") or mid or ""),
            "source": source,
            "description": str(row.get("description") or row.get("note") or ""),
            "size": _size(source),
            "builtin_default": bool(row.get("default")),
            "provider": str(row.get("provider") or ""),
            "origin": "builtin" if (not is_imported or mid in promoted) else "imported",
            "promoted": mid in promoted,
            "is_imported": is_imported,
            "params": [str(key) for key in (row.get("params") or {}).keys()],
        })
    out = [item for item in out if item["id"]]
    for extra in EXTRA_BUILTIN:
        source = extra["source"]
        if not _workflow_path(source) or not _workflow_path(source).is_file():
            continue          # 文件不在（比如别的仓库复用本模块）就静默跳过
        iid = "file/" + source
        out.append({
            "id": iid,
            "slot": extra["slot"],
            "name": extra["name"],
            "source": source,
            "description": extra["description"],
            "size": _size(source),
            "builtin_default": False,
            "provider": "workflows",
            "origin": "builtin",
            "promoted": iid in promoted,
            "is_imported": False,
            "params": [],
        })
    return out


def available_items(builtin: list[dict], custom: list[dict]) -> list[dict]:
    """workflows/ 下尚未登记的文件，供「添加自定义工作流」下拉挑选。"""
    taken = {str(item.get("source") or "") for item in builtin + custom}
    root = Path(config.WORKFLOW_DIR)
    if not root.is_dir():
        return []
    out: list[dict] = []
    for path in sorted(root.rglob("*.json")):
        rel = path.relative_to(root).as_posix()
        if rel in taken or not _workflow_path(rel):
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        out.append({"name": rel, "title": path.stem, "size": size,
                    "size_label": _describe_size(size)})
    return out[:400]


def _resolve(slot: str, builtin: list[dict], state: dict) -> dict:
    hidden = set(state["hidden"])
    promoted = set(state["promoted"])
    items: list[dict] = []
    for item in builtin:
        if item["slot"] != slot or item["id"] in hidden:
            continue
        row = {k: v for k, v in item.items() if k != "builtin_default"}
        # 导入/自定义项默认不算「内置」，除非用户显式 promote 过
        row["origin"] = "builtin" if item["id"] in promoted else str(item.get("origin") or "builtin")
        row["promoted"] = item["id"] in promoted
        row["is_builtin"] = row["origin"] == "builtin"
        row["size_label"] = _describe_size(item["size"])
        items.append(row)
    for item in state["custom"]:
        if str(item.get("slot") or "") != slot:
            continue
        size = _size(str(item.get("source") or ""))
        cid = str(item["id"])
        is_builtin = cid in promoted
        items.append({"id": cid, "slot": slot,
                      "name": str(item.get("name") or cid),
                      "source": str(item.get("source") or ""),
                      "description": str(item.get("description") or ""),
                      "size": size, "size_label": _describe_size(size),
                      "provider": "custom",
                      "origin": "builtin" if is_builtin else "custom",
                      "promoted": is_builtin, "is_builtin": is_builtin,
                      "is_imported": False, "params": []})
    ids = {item["id"] for item in items}
    wanted = state["defaults"].get(slot, "")
    if wanted not in ids:
        # 用户自己的条目（导入 / 手工登记 / Pin 过的）优先当槽位默认；
        # 随仓库分发的内置 default 只是「没有用户条目」时的兜底——用户装好的
        # 才是真的能跑的那条，别让出厂模板压住它。
        wanted = next((item["id"] for item in items
                       if item.get("origin") in ("imported", "custom")
                       or item.get("promoted")), "")
    if wanted not in ids:
        wanted = next((item["id"] for item in builtin
                       if item["slot"] == slot and item["builtin_default"]
                       and item["id"] in ids), "")
    if wanted not in ids:
        wanted = items[0]["id"] if items else ""
    for item in items:
        item["is_default"] = bool(wanted) and item["id"] == wanted
    return {"items": items, "default_id": wanted,
            "default_is_builtin": any(i["id"] == wanted and i["is_builtin"] for i in items)}


def catalog() -> dict:
    state = _read()
    builtin = builtin_items(state)
    slots = [{**spec, **_resolve(spec["id"], builtin, state), "count": 0} for spec in SLOTS]
    for row in slots:
        row["count"] = len(row["items"])
    available = available_items(builtin, state["custom"])
    promoted = sum(1 for row in slots for item in row["items"] if item.get("promoted"))
    imported = sum(1 for row in slots for item in row["items"] if item.get("origin") == "imported")
    return {
        "version": REGISTRY_VERSION,
        "format": EXPORT_FORMAT,
        "link_mode": "exchange",   # 「配置工作流」跳互通中心；local 版改成 raw 直接看 JSON
        "features": [FEATURE, "workflow-promote"],
        "groups": GROUPS,
        "slots": slots,
        "available": available,
        "totals": {"slots": len(slots), "builtin": len(builtin),
                   "custom": len(state["custom"]), "available": len(available),
                   "promoted": promoted, "imported": imported},
    }


def promoted_ids() -> set[str]:
    """给 /api/gen/models 用：只读一次状态，返回被「设为内置」的模型 id 集合。

    不构建整个 catalog（那会扫 workflows/），画布模型下拉是热路径，越轻越好。
    """
    return set(_read()["promoted"])


def hidden_ids() -> set[str]:
    """给 gen_catalog.models 用：只读一次状态，返回被用户隐藏的模型 id 集合。

    与 promoted_ids 同规格（热路径不构建 catalog、不扫 workflows/）。
    """
    return set(_read()["hidden"])


def ensure_visible(item_id: str) -> bool:
    """把 id 从「已移除」清单里摘掉，返回是否有改动。

    「已移除」是一种用户意图（软删），但**装回来的应用必须能看见**：应用包导入后
    同 id 还在 hidden 里，用户会以为导入失败——包在、文件在、列表里没有，
    这是最难自查的一类问题。撤销隐藏只动注册表，不碰模型文件。
    """
    text = str(item_id or "").strip()
    if not text:
        return False
    state = _read()
    ids = set(state["hidden"])
    if text not in ids:
        return False
    ids.discard(text)
    state["hidden"] = sorted(ids)
    _write(state)
    return True


def default_for_kind(kind: str) -> str:
    """给 gen_catalog.default_model(kind) 用：只解析该 kind 的槽位，不扫全部文件。

    判据是「这个 id 是否真的在生成目录里」：导入模型的 id 恰好以 `custom/` 开头，
    旧实现一律把它过滤掉，会导致用户在设置页把导入模型设为默认后绑定失效。
    """
    from . import gen_catalog
    spec = next((item for item in SLOTS if item.get("kind") == kind), None)
    if not spec:
        return ""
    state = _read()
    resolved = _resolve(spec["id"], builtin_items(state), state)
    chosen = resolved["default_id"]
    if not chosen:
        return ""
    valid = {str(row.get("id") or "") for row in gen_catalog.models()}
    return chosen if chosen in valid else ""


# ---------------------------------------------------------------- API

@router.get("/api/workflow-registry")
async def get_registry():
    return catalog()


@router.post("/api/workflow-registry/default")
async def set_default(payload: dict):
    slot = str(payload.get("slot") or "").strip()
    item_id = str(payload.get("item_id") or "").strip()
    if slot not in SLOT_IDS or not item_id:
        raise HTTPException(status_code=400, detail="需要有效的 slot 和 item_id")
    state = _read()
    resolved = _resolve(slot, builtin_items(state), state)
    if item_id not in {item["id"] for item in resolved["items"]}:
        raise HTTPException(status_code=404, detail="这个槽位里没有该工作流")
    state["defaults"][slot] = item_id
    _write(state)
    return {"ok": True, "slot": slot, "item_id": item_id,
            "note": "已设为默认（只改注册表，不动工作流文件）"}


@router.post("/api/workflow-registry/items")
async def add_item(payload: dict):
    slot = str(payload.get("slot") or "").strip()
    name = str(payload.get("name") or "").strip()[:80]
    source = str(payload.get("source") or "").strip()
    description = str(payload.get("description") or "").strip()[:160]
    if slot not in SLOT_IDS or not name:
        raise HTTPException(status_code=400, detail="需要有效的 slot 和工作流名称")
    if not _workflow_path(source) or not _workflow_path(source).is_file():
        raise HTTPException(status_code=400, detail="source 必须是 workflows/ 下已存在的 .json")
    state = _read()
    if any(str(item.get("source") or "") == source and str(item.get("slot") or "") == slot
           for item in state["custom"]):
        raise HTTPException(status_code=400, detail="这个工作流已登记在该槽位")
    item = {"id": "custom/" + uuid.uuid4().hex[:10], "slot": slot, "name": name,
            "source": source, "description": description}
    state["custom"].append(item)
    _write(state)
    return {"ok": True, "item": item, "note": "已登记为自定义工作流"}


@router.delete("/api/workflow-registry/items")
async def remove_item(payload: dict):
    """从应用库移除一个模型／工作流条目。

    - 手工登记的自定义项：真删（只摘登记，工作流文件不动）
    - 目录里的内置 / 本地 / 云端 / 已接入：软删——进 hidden 清单，从菜单与应用库消失，
      文件与代码里的 CATALOG 条目一概不动，可在应用库「已移除」区一键恢复。
      内置模型也可以这么移除（应用库统一管控口径），默认绑定顺带清掉，
      避免槽位默认指向一个已经摘掉的条目。
    """
    item_id = str(payload.get("item_id") or "").strip()
    if not item_id:
        raise HTTPException(status_code=400, detail="需要 item_id")
    from . import gen_catalog
    state = _read()
    custom_ids = {str(item.get("id") or "") for item in state["custom"]}
    # 目录里的模型（含已隐藏的）都能认：内置应用也要允许从应用库移除
    catalog_ids = {str(row.get("id") or "")
                   for row in gen_catalog.models(include_hidden=True)}
    known_ids = {item["id"] for item in builtin_items(state)} | custom_ids | catalog_ids
    if item_id not in known_ids:
        raise HTTPException(status_code=404, detail="模型目录里没有这个 id")
    if item_id in custom_ids:
        # 手工登记的自定义项：真删
        state["custom"] = [item for item in state["custom"]
                           if str(item.get("id") or "") != item_id]
        note = "已移除自定义工作流"
    else:
        # 目录里的内置 / 本地 / 云端 / 已接入：只隐藏，不删文件，可用「恢复显示」找回
        if item_id not in state["hidden"]:
            state["hidden"].append(item_id)
        note = "已从应用库移除（工作流文件保留），可在「已移除」区恢复显示"
    state["promoted"] = [x for x in state["promoted"] if x != item_id]
    for slot, chosen in list(state["defaults"].items()):
        if chosen == item_id:
            del state["defaults"][slot]
    _write(state)
    return {"ok": True, "item_id": item_id, "note": note}


@router.post("/api/workflow-registry/reset")
async def reset_slot(payload: dict):
    slot = str(payload.get("slot") or "").strip()
    if slot not in SLOT_IDS:
        raise HTTPException(status_code=400, detail="需要有效的 slot")
    state = _read()
    builtin = builtin_items(state)
    state["defaults"].pop(slot, None)
    # 恢复出厂只清「没转内置」的自定义项；用户「设为内置」的条目是资产，必须保留
    promoted = set(state["promoted"])
    removed = {str(item.get("id") or "") for item in state["custom"]
               if str(item.get("slot") or "") == slot
               and str(item.get("id") or "") not in promoted}
    state["custom"] = [item for item in state["custom"]
                       if str(item.get("id") or "") not in removed]
    builtin_ids = {item["id"] for item in builtin if item["slot"] == slot}
    state["hidden"] = [item for item in state["hidden"] if item not in builtin_ids]
    state["promoted"] = [x for x in state["promoted"] if x not in removed]
    _write(state)
    return {"ok": True, "slot": slot,
            "note": "已恢复该槽位的出厂默认值（转为内置的条目保留）"}


@router.post("/api/workflow-registry/clear-all")
async def clear_all():
    """全部恢复出厂：defaults / custom / hidden / promoted 一次清空。

    清空前把当前状态整份备份到 data/workflow_registry_backup_<时间戳>.json，
    随时可用「导入配置」把备份原样灌回来（导入是合并式：备份里的 custom 指向
    的文件若已不在 workflows/ 下会被自动跳过，不会留下死条目）。
    """
    state = _read()
    backup = f"workflow_registry_backup_{int(time.time())}.json"
    path = Path(config.DATA_DIR) / backup
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="workflow_registry_", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise
    _write(_blank())
    return {"ok": True, "backup": backup,
            "note": f"已全部恢复出厂。原配置已备份为 data/{backup}，可用「导入配置」找回"}


def _promote_targets(state: dict) -> set[str]:
    """可「设为内置」的候选 = 导入模型 + 手工登记的自定义项（出厂内置本来就不需要）。

    promoted 过的条目 origin 会翻成 builtin（builtin_items：`mid in promoted` 优先），
    但它仍是「曾经导入」的用户资产——重复 promote 必须幂等返回 200，不能因为
    origin 变了就 404「只有导入或自定义的工作流能设为内置」（小白双击按钮即撞）。
    """
    out = {item["id"] for item in builtin_items(state)
           if item.get("origin") == "imported" or item.get("promoted")}
    out |= {str(item.get("id") or "") for item in state["custom"]}
    return {x for x in out if x}


@router.post("/api/workflow-registry/promote")
async def promote_item(payload: dict):
    """把用户上传/导入的工作流（或自定义登记项）转为「系统内置」。

    只写 data/workflow_registry.json 的 promoted 列表：不改工作流文件、不改目录条目、
    不复制 JSON。转内置后该模型出现在内置清单里、可设为默认、画布提示词面板按它
    自己的 params 动态渲染；「恢复出厂」不会摘掉这个标记（那是用户的资产）。
    """
    item_id = str(payload.get("item_id") or "").strip()
    if not item_id:
        raise HTTPException(status_code=400, detail="需要 item_id")
    state = _read()
    if item_id not in _promote_targets(state):
        raise HTTPException(status_code=404, detail="只有导入或自定义的工作流能设为内置")
    if item_id in state["promoted"]:
        return {"ok": True, "item_id": item_id, "promoted": True,
                "note": "这条已经是内置了"}
    state["promoted"].append(item_id)
    _write(state)
    return {"ok": True, "item_id": item_id, "promoted": True,
            "note": "已转为内置：出现在内置清单里，可设为默认，参数随模型在提示词面板动态变化"}


@router.post("/api/workflow-registry/demote")
async def demote_item(payload: dict):
    """取消内置：回到「已接入 / 自定义」身份，不删任何文件。"""
    item_id = str(payload.get("item_id") or "").strip()
    if not item_id:
        raise HTTPException(status_code=400, detail="需要 item_id")
    state = _read()
    before = len(state["promoted"])
    state["promoted"] = [x for x in state["promoted"] if x != item_id]
    _write(state)
    return {"ok": True, "item_id": item_id, "promoted": False,
            "note": "已取消内置" if len(state["promoted"]) != before else "这条本来就不是内置"}


@router.post("/api/workflow-registry/hide")
async def hide_item(payload: dict):
    """隐藏 / 恢复显示一个模型（应用库统一管控内置与云端的入口）。

    只从目录列表里摘掉：模型文件、代码里的 CATALOG 条目、老画布的绑定一概不动。
    按 id 解析仍可用（gen_catalog.model 走 include_hidden），恢复显示就是 hidden=false。
    """
    item_id = str(payload.get("item_id") or "").strip()
    hidden = bool(payload.get("hidden", True))
    if not item_id:
        raise HTTPException(status_code=400, detail="需要 item_id")
    from . import gen_catalog
    known = {str(row.get("id") or "") for row in gen_catalog.models(include_hidden=True)}
    if item_id not in known:
        raise HTTPException(status_code=404, detail="模型目录里没有这个 id")
    state = _read()
    ids = set(state["hidden"])
    if hidden:
        ids.add(item_id)
    else:
        ids.discard(item_id)
    state["hidden"] = sorted(ids)
    _write(state)
    return {"ok": True, "item_id": item_id, "hidden": hidden,
            "note": "已隐藏：画布模型菜单与应用库不再列出，旧画布绑定仍可生成"
                    if hidden else "已恢复显示"}


@router.get("/api/workflow-registry/export")
async def export_config():
    return {"format": EXPORT_FORMAT, "version": REGISTRY_VERSION, **_read()}


@router.post("/api/workflow-registry/import")
async def import_config(payload: dict):
    if not isinstance(payload, dict) or payload.get("format") not in (None, EXPORT_FORMAT):
        raise HTTPException(status_code=400, detail="不是工作流注册表配置文件")
    state = _read()
    incoming_defaults = payload.get("defaults")
    incoming_custom = payload.get("custom")
    incoming_hidden = payload.get("hidden")
    incoming_promoted = payload.get("promoted")
    valid_ids = {item["id"] for item in builtin_items(state)}
    if isinstance(incoming_defaults, dict):
        for slot, item_id in incoming_defaults.items():
            if slot in SLOT_IDS and str(item_id):
                state["defaults"][str(slot)] = str(item_id)
    added = 0
    if isinstance(incoming_custom, list):
        known = {str(item.get("id")) for item in state["custom"]}
        for item in incoming_custom:
            if not isinstance(item, dict) or str(item.get("slot") or "") not in SLOT_IDS:
                continue
            source = str(item.get("source") or "")
            if not _workflow_path(source) or not _workflow_path(source).is_file():
                continue
            item_id = str(item.get("id") or "") or "custom/" + uuid.uuid4().hex[:10]
            if item_id in known or item_id in valid_ids:
                continue
            state["custom"].append({"id": item_id, "slot": str(item["slot"]),
                                    "name": str(item.get("name") or item_id)[:80],
                                    "source": source,
                                    "description": str(item.get("description") or "")[:160]})
            known.add(item_id)
            added += 1
    if isinstance(incoming_hidden, list):
        state["hidden"] = sorted(set(state["hidden"]) |
                                 {str(x) for x in incoming_hidden if str(x) in valid_ids})
    promoted_added = 0
    if isinstance(incoming_promoted, list):
        custom_ids = {str(item.get("id") or "") for item in state["custom"]}
        for item_id in incoming_promoted:
            iid = str(item_id)
            if iid and (iid in valid_ids or iid in custom_ids) and iid not in state["promoted"]:
                state["promoted"].append(iid)
                promoted_added += 1
    _write(state)
    return {"ok": True, "custom_added": added, "promoted_added": promoted_added,
            "note": "已合并配置；内置清单与已有自定义项不会被覆盖"}
