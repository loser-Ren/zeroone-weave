# -*- coding: utf-8 -*-
# hardcode-audit: data-layer —— 本文件就是那份数据（目录/档位/绑定表），审计跳过
"""统一生成目录（P0 基线固化）：provider 清单 + 模型条目 + 参数声明。

为什么要一张目录：
  画布/页面以前各自硬编码模板名与节点号（`H3_VIDEO_WORKFLOWS`、`IMAGE_MODELS`），
  加一个模板要改好几处前端。这里把「有哪些模型、每个模型吃哪些参数、能力到哪」
  收成一份数据，前端只按声明渲染，后端按声明路由。

四层来源，优先级从低到高：
  0. `workflows/_spec/builtin_apps.json`（随仓库分发的内置模板清单，见
     `app/workflow_builtin.py`：模板本体在 `workflows/canvas/`，清单只给门面）
  1. 本文件的 `CATALOG` / `PROVIDERS`（代码内置基线，目前为空）
  2. `data/gen_catalog.json` / `data/gen_providers.json`（存在即按 id 覆盖/追加）
  3. 「模型接入」页登记的连接与模型（`data/providers.json`，见 `provider_store`）

红线：pinned 条目只加不删；旧 id 永远保留，升级 = 新增一条并改 `default` 指向。
"""
from __future__ import annotations

import copy
import json
import threading
from typing import Any, Optional

from . import capability as capability_mod
from . import capability_profile
from . import config, diag, domains, ops as ops_def, workflow_builtin

KINDS = ("video-h3", "image", "video-generic", "upscale", "audio")

H3_ASPECTS = [
    "16:9 (Widescreen)", "9:16 (Portrait Widescreen)", "1:1 (Square)",
    "4:3 (Standard)", "3:4 (Portrait Standard)", "21:9 (Ultrawide)",
]

H3_PARAMS: dict[str, dict] = {
    "duration_seconds": {"label": "时长（秒）", "type": "number", "min": 1, "max": 12,
                         "step": 1, "default": 5,
                         "hint": "引擎内部按 17k+5 帧网格换算，单段 ≤12 秒"},
    "aspect_ratio": {"label": "画幅", "type": "select", "options": H3_ASPECTS,
                     "default": H3_ASPECTS[0]},
    "megapixels": {"label": "清晰度（MP）", "type": "select",
                   "options": ["0.7", "1.0", "1.5"], "default": "0.7"},
    "seed": {"label": "种子", "type": "number", "min": 0, "max": 4294967295,
             "step": 1, "default": 0, "hint": "0 = 每次随机"},
}

H3_INPUTS = {
    "images": {"label": "参考图", "max": 9, "accept": "image"},
    "videos": {"label": "参考视频", "max": 3, "accept": "video"},
    "audios": {"label": "参考音频", "max": 3, "accept": "audio"},
    "context_video": {"label": "接续源视频", "max": 1, "accept": "video"},
}


def _h3_request(images: int, videos: int, audios: int, *, size: bool = True,
                drive_audio: bool = False, context_slot: str = "") -> dict:
    """H3 系模板的调用落点（以前写死在 h3-canvas.js 的 runVideo 里）。

    `params` 是普通参数（值 → 节点.输入），`refs` 是参考素材：每挂一份素材就要新
    建一个加载节点，节点号从 `loader.id_base` 起顺延，然后把 `[节点, 0]` 写进
    `slot` 里的 `{i}` 位。`clear_refs` 表示每次先把所有槽位写成 null —— 模板里
    预置的素材文件名不能被上一次的参考图顶掉。

    `drive_audio` 是口型模板特有的：第 0 条音频不吃 `ref_audios`，而是进
    `drive_audio`，并把 audio_mode / task_type 改成「锁源音」。这不是代码分支，
    是这份模板的事实，所以写在声明里。
    """
    params: dict[str, Any] = {
        "prompt": "138.value",
        "duration": {"at": "132.value", "from": "duration", "default": 5},
        "seed": "129.noise_seed",
    }
    if size:
        # 女团 MV 模板把尺寸钉在 1344×768，没有 ResolutionSelector 节点，不声明
        params["aspect_ratio"] = "115.aspect_ratio"
        params["megapixels"] = {"at": "115.megapixels", "from": "megapixels", "default": 0.7}
    refs: dict[str, Any] = {}
    if images:
        refs["images"] = {"slot": "136.ref_images.ref_image_{i}", "max": images,
                          "loader": {"class_type": "LoadImage", "input": "image",
                                     "id_base": 9000, "title": "参考图 {n}"}}
    if videos:
        refs["videos"] = {"slot": "136.ref_videos.ref_video_{i}", "max": videos,
                          "loader": {"class_type": "LoadVideo", "input": "file",
                                     "id_base": 9040, "title": "参考视频 {n}"},
                          # 视频要先拆成帧再进参考槽，拆帧节点紧跟加载节点编号
                          "via": {"class_type": "GetVideoComponents", "input": "video",
                                  "id_base": 9050, "title": "参考视频帧 {n}"}}
    if audios:
        audio: dict[str, Any] = {"slot": "136.ref_audios.ref_audio_{i}", "max": audios,
                                 "loader": {"class_type": "LoadAudio", "input": "audio",
                                            "id_base": 9060, "title": "参考音频 {n}"}}
        if drive_audio:
            audio["drive"] = {"index": 0, "slot": "136.drive_audio",
                              "set": {"136.audio_mode": "lock_source",
                                      "136.task_type": "Ref2VA"},
                              "title": "源音频 drive_audio"}
        refs["audios"] = audio
    if context_slot:
        # 接续模板的源视频写进模板里**已经存在**的 LoadVideo（`direct`），
        # 不新建加载节点：那个节点的输出还连着引擎的 context 输入。
        refs["context"] = {"slot": context_slot, "max": 1, "direct": True,
                           "title": "接续源视频"}
    clear = [name for name in refs if name != "context"]
    return {"type": "minimax-h3", "params": params, "refs": refs,
            "clear_refs": clear}


def _h3(model_id: str, label: str, workflow: str, *, note: str = "", default: bool = False,
        lipsync: bool = False, anchor: bool = False, two_pass: bool = False,
        images: int = 9, videos: int = 3, audios: int = 3, short: str = "",
        size: bool = True) -> dict:
    return {
        "id": model_id,
        "provider": "h3",
        "kind": "video-h3",
        "label": label,
        # 卡片 / 胶囊上的短名：以前是 h3-canvas.js 里 H3_VIDEO_WORKFLOWS 的一份副本
        "short": short or label,
        "note": note,
        "workflow": workflow,
        "contract": workflow.rsplit(".", 1)[0] + ".config.json",
        "mode": "video",
        "default": default,
        "params": dict(H3_PARAMS),
        "inputs": {**H3_INPUTS,
                   "images": {**H3_INPUTS["images"], "max": images},
                   "videos": {**H3_INPUTS["videos"], "max": videos},
                   "audios": {**H3_INPUTS["audios"], "max": audios}},
        "capabilities": {"ref_slots": {"image": images, "video": videos, "audio": audios},
                         "lipsync": lipsync, "anchor": anchor, "two_pass": two_pass},
        # 工具能力：资源层拿它判断「这个工作流能不能干当前这个模式」。
        # 从 lipsync / anchor 标志推，不另抄一份 —— 标志本来就是「这模板干什么用的」。
        "modes": ["i2v", "lipsync"] if lipsync else ["t2v", "i2v", "ref2v"],
        "request": _h3_request(images, videos, audios, size=size, drive_audio=lipsync,
                               context_slot="900.file" if anchor else ""),
        "pinned": {"rev": "2026-11-08", "lint": "pass", "typecheck": "pass"},
    }


# 代码内置条目一律不写在这里：
#   · 随仓库分发的模板 → `workflows/_spec/builtin_apps.json`（`app/workflow_builtin.py`），
#     模板本体在 `workflows/canvas/`，清单只写门面；模板文件不在就自己跳过。
#   · 用户上传的工作流 → 「模型接入」页（`data/gen_catalog.json`，id 前缀 `custom/`）。
# 以前那 18 条硬编码模板把节点号、权重名、尺寸档全绑在本机环境上，换台机器就是
# Value not in list；现在清单里的每条都指着仓库内的模板 + 契约，模型文件名是占位符
# （`.env` 的 SIMPLE_MODEL_MAP 还原），换机器只改 .env，不碰清单。
# 兼容层保留：`data/gen_catalog.json` 仍按 id 覆盖/追加，能盖掉内置条目的门面。
CATALOG: list[dict] = []

# provider 也只留本地 ComfyUI：H3 专用引擎与云端厂商都跟着内置条目一起撤了。
# 想接云端，用「模型接入」页登记（`data/providers.json`），或往
# `data/gen_providers.json` 追加（存在即合并），不改这份代码。
PROVIDERS: list[dict] = [
    # label 只说类别不说机器位置：comfy-local 是自托管 ComfyUI，也能跑云端执行端。
    # 写「本地」会让云端任务在厂商标签上被误读成跑在本机。
    {"id": "comfy-local", "label": "ComfyUI", "adapter": "comfy", "base": "",
     "enabled": True, "note": "ComfyUI 工作流（上传什么跑什么，本机或云端执行端）"},
]

# 厂商品牌名：`provider` 是执行端 id（comfy-local / 用户自定义连接），
# 界面上要回答的却是「这是谁家的应用」。别名表只做**显示名**归一，执行侧仍按
# provider 路由——展示口径不能漏进生成链。
# 只登记确实接过或明确要接的厂商；未命中的按 provider 清单的 label 兜底，
# 再兜不住就原样显示（宁可见 id，也不要编一个假品牌）。
VENDOR_LABELS: dict[str, str] = {
    # 类别名，不是机器位置——同一条 ComfyUI 链路可落本机也可落云端执行端
    "comfy-local": "ComfyUI",
    # 已下线厂商：只为旧画布 / 旧应用里的历史绑定保留显示名，别把品牌名清成机器 id。
    # 执行侧已没有 runninghub 这条链路（2026-11-22 拆除），新条目不会再产生这个值。
    "runninghub": "RunningHub",
    "h3": "MiniMax H3",
    "minimax": "MiniMax",
    "liblib": "LiblibAI",
    "krea": "Krea",
    "jimeng": "即梦",
    "doubao": "豆包",
    "kling": "可灵",
    "vidu": "Vidu",
    "openai": "OpenAI",
    "google": "Google",
    "anthropic": "Anthropic",
    "elevenlabs": "ElevenLabs",
}


def vendor_label(provider_id: str) -> str:
    """厂商显示名：别名表 → provider 清单 label → provider 原值。

    别名表优先是有意的：已下线厂商（`runninghub`）与外部模型都没有内置 provider
    记录，只靠清单兜底会露出小写机器 id；而 `comfy-local` 的清单 label 已经是对的中文名。
    """
    pid = str(provider_id or "").strip()
    if not pid:
        return ""
    hit = VENDOR_LABELS.get(pid.lower())
    if hit:
        return hit
    row = provider_of(pid)
    if row and row.get("label"):
        return str(row["label"])
    return pid


def _read_json(path, default: Any) -> Any:
    try:
        if not path.is_file():
            return default
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        diag.note("gen_catalog.read", exc, str(path))
        return default


def _merge(base: list[dict], extra: list[dict]) -> list[dict]:
    """按 id 覆盖/追加；顺序沿用 base，新条目追加到末尾。"""
    rows = [dict(item) for item in base]
    index = {str(item.get("id")): pos for pos, item in enumerate(rows)}
    for item in extra or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        model_id = str(item["id"])
        if model_id in index:
            rows[index[model_id]] = {**rows[index[model_id]], **item}
        else:
            index[model_id] = len(rows)
            rows.append(item)
    return rows


def providers() -> list[dict]:
    """provider 清单（含配置状态；key 只回显「配没配」，不回显值）。"""
    raw = _read_json(config.GEN_PROVIDERS_FILE, {})
    extra = raw.get("providers") if isinstance(raw, dict) else None
    rows = _merge(PROVIDERS, extra if isinstance(extra, list) else [])
    for row in rows:
        if row.get("id") == "comfy-local":
            row["base"] = config.COMFY_URL
        # 自定义连接靠 `api_key_env` 声明「凭据从环境变量读」；本进程没法替它验证，
        # 一律按「已声明即可用」处理，真正的鉴权失败由执行侧报错。
        row["configured"] = True
    return rows


def provider_of(provider_id: str) -> Optional[dict]:
    for row in providers():
        if row.get("id") == provider_id:
            return row
    return None


def _capability_of(row: dict) -> str:
    """统一分类：图片 / 视频 / 文本 / 音频 / 多模态。外部模型显式声明，其余按产物兜底。"""
    declared = str(row.get("capability") or "").lower()
    if declared in ("image", "video", "text", "audio", "multimodal"):
        return declared
    if (row.get("capabilities") or {}).get("multimodal"):
        return "multimodal"
    kind = str(row.get("kind") or "").lower()
    mode = str(row.get("mode") or "").lower()
    if "video" in kind or mode == "video":
        return "video"
    if kind == "audio" or mode == "audio":
        return "audio"
    if kind == "text" or mode == "text":
        return "text"
    return "image"


def _source_of(row: dict) -> str:
    """来源：内置引擎 / 本地 ComfyUI（含用户导入）/ 云端 / 外部 API。"""
    declared = str(row.get("source_kind") or "").lower()
    if declared in ("builtin", "local", "cloud", "external", "imported"):
        return declared
    mid = str(row.get("id") or "")
    provider = str(row.get("provider") or "")
    if provider == "h3":
        return "builtin"
    if mid.startswith("custom/") or (row.get("capabilities") or {}).get("imported"):
        return "imported"
    if (row.get("capabilities") or {}).get("external") or provider not in ("h3", "comfy-local", ""):
        return "external"
    return "local"


def _billing_of(row: dict, source: str) -> str:
    """计费口径：本地免费 / 云端或外部按标记（默认 credits）/ 未知。"""
    declared = str(row.get("billing") or "").lower()
    if declared in ("free", "credits", "unknown"):
        return declared
    return "free" if source in ("builtin", "local", "imported") else "credits"


# 视频用途：先按用途分组、再按来源分节（统一视频模型选择器用）
VIDEO_PURPOSES: list[dict] = [
    {"id": "t2v", "name": "文生视频", "desc": "只写提示词，从文字生成视频"},
    {"id": "i2v", "name": "图生视频", "desc": "挂一张参考图/首尾帧生成视频"},
    {"id": "r2v", "name": "参考生视频", "desc": "用参考图锁定人物/服装/场景，再生成新画面"},
    {"id": "lipsync", "name": "对口型 / 唱段", "desc": "用一条音频驱动口型，音频原样保留"},
    {"id": "anchor", "name": "段间接续", "desc": "接上一段尾帧继续生成"},
    {"id": "general", "name": "通用 / 多参考", "desc": "可同时挂多张图/视频/音频的通用模板"},
]
VIDEO_PURPOSE_IDS = {item["id"] for item in VIDEO_PURPOSES}


def _video_purpose(row: dict) -> str:
    """按 id / label / mode 推断用途；外部模型可显式声明 purpose 覆盖。"""
    declared = str(row.get("purpose") or "").lower()
    if declared in VIDEO_PURPOSE_IDS:
        return declared
    if _capability_of(row) != "video":
        return ""
    hay = (str(row.get("id") or "") + " " + str(row.get("label") or "") + " " +
           str(row.get("note") or "")).lower()
    mode = str(row.get("mode") or "").lower()
    # 只用人工核对过的动作（声明 / 内置画像）来分组：`contract` 是按变量名推的、
    # `derived` 是从 capability 粗推的，拿它们分组会把自制应用全塞进文生视频，
    # 用户反而找不到自己那条通用模板。这两档继续走下面的名字规则。
    ops = [str(item) for item in (row.get("ops") or [])]
    if str(row.get("ops_source") or "") in ("user", "profile"):
        if "video.flf2v" in ops:
            return "i2v"
        if "video.r2v" in ops and "video.t2v" not in ops:
            return "r2v"
        if "video.t2v" in ops:
            return "t2v"
    if "lipsync" in hay or "口型" in hay or "唱段" in hay or "lock_source" in hay:
        return "lipsync"
    if "anchor" in hay or "接续" in hay or "尾帧" in hay and "钉" in hay:
        return "anchor"
    if "首尾帧" in hay or "frame" in hay or "fl2v" in hay:
        return "i2v"
    if "t2v" in hay or "文生视频" in hay or mode == "text":
        return "t2v"
    if "i2v" in hay or "图生视频" in hay or mode == "image":
        return "i2v"
    return "general"


def _check_request(row: dict) -> None:
    """request 是给执行器看的落点表，写错了不该等到点生成才炸。

    不合规就地摘掉并记一条 diag：目录还能用，这个工具会在组装请求时报
    tool_no_request，而不是悄悄把参数丢进一个不存在的节点号。
    """
    req = row.get("request")
    if req is None:
        return
    bad = ""
    if not isinstance(req, dict) or not isinstance(req.get("params"), dict) or not req["params"]:
        bad = "request.params 必须是非空对象"
    elif not str(row.get("workflow") or ""):
        bad = "声明了 request 却没有 workflow"
    else:
        for name, item in req["params"].items():
            at = item if isinstance(item, str) else (item or {}).get("at")
            if not isinstance(at, str) or "." not in at:
                bad = f"request.params.{name} 的落点必须是「节点号.输入名」"
                break
            if isinstance(item, dict) and item.get("from") and "const" in item:
                bad = f"request.params.{name} 不能同时声明 from 与 const"
                break
        bad = bad or _check_refs(req)
        bad = bad or _check_base_lora(req)
    if bad:
        diag.note("gen_catalog.request." + str(row.get("id") or "?"), ValueError(bad))
        row.pop("request", None)


def _check_refs(req: dict) -> str:
    """参考素材声明：槽位 + 加载节点 + 可选 drive 改写。"""
    refs = req.get("refs")
    if refs is None:
        return ""
    if not isinstance(refs, dict):
        return "request.refs 必须是对象"
    for name, spec in refs.items():
        if not isinstance(spec, dict):
            return f"request.refs.{name} 必须是对象"
        slot = str(spec.get("slot") or "")
        paths = spec.get("slots")
        if paths is not None:
            # 逐条落点：槽位分散在不同节点（qwen 编辑 425/431/447）或同节点不同字段
            # （首尾帧 136.first_frame / 136.last_frame）时，没有 {i} 模板可用，
            # 只能一条对一槽。这里放行，但每条都必须是「节点号.输入名」。
            if not isinstance(paths, list) or not paths:
                return f"request.refs.{name}.slots 必须是非空数组"
            for item in paths:
                if not isinstance(item, str) or "." not in item:
                    return f"request.refs.{name}.slots 每项必须是「节点号.输入名」"
            if int(spec.get("max") or 0) != len(paths):
                return f"request.refs.{name}.max 必须等于 slots 条数"
            if spec.get("direct"):
                continue
        else:
            if spec.get("direct"):
                # 直接写模板里已有的节点：落点是固定的「节点号.输入名」，没有下标
                if "." not in slot:
                    return f"request.refs.{name}.slot 必须是「节点号.输入名」"
                continue
            if "{" not in slot or "." not in slot:
                # 单条源音（口型模板的 drive_audio）：模板里根本没有 ref_audios 列表，
                # 槽就是条件节点上那一个输入，不存在下标。只有「drive 指到第 0 条 + max=1」
                # 这一种情形成立，别的单值槽照旧报错。
                drive0 = spec.get("drive") if isinstance(spec.get("drive"), dict) else {}
                if not (drive0.get("index") == 0 and "." in slot
                        and int(spec.get("max") or 0) == 1):
                    return f"request.refs.{name}.slot 必须是「节点号.输入名_{{i}}」"
        if int(spec.get("max") or 0) <= 0:
            return f"request.refs.{name}.max 必须是正整数"
        if spec.get("direct"):
            continue          # 直接写进模板里已有的节点，不需要加载节点
        loader = spec.get("loader")
        if not isinstance(loader, dict) or not loader.get("class_type") or not loader.get("input"):
            return f"request.refs.{name}.loader 需要 class_type 与 input"
        if not isinstance(loader.get("id_base"), int):
            return f"request.refs.{name}.loader.id_base 必须是整数节点号"
        via = spec.get("via")
        if via is not None and (not isinstance(via, dict) or not via.get("id_base")):
            return f"request.refs.{name}.via 需要 id_base"
        drive = spec.get("drive")
        if drive is not None:
            if not isinstance(drive, dict) or "." not in str(drive.get("slot") or ""):
                return f"request.refs.{name}.drive.slot 必须是「节点号.输入名」"
            if not isinstance(drive.get("set") or {}, dict):
                return f"request.refs.{name}.drive.set 必须是对象"
    for name in req.get("clear_refs") or []:
        if name not in refs:
            return f"request.clear_refs 里的 {name} 没有在 refs 里声明"
    return ""


def _check_base_lora(req: dict) -> str:
    """基座 / LoRA 落点：四个节点号缺一不可，否则改接不上采样器。"""
    spec = req.get("base_lora")
    if spec is None:
        return ""
    if not isinstance(spec, dict):
        return "request.base_lora 必须是对象"
    for key in ("unet", "clip", "lora"):
        if not str(spec.get(key) or ""):
            return f"request.base_lora.{key} 不能为空"
    if not isinstance(spec.get("samplers"), list) or not spec["samplers"]:
        return "request.base_lora.samplers 必须是非空数组"
    return ""


def enrich(row: dict) -> dict:
    """给每条模型补统一元数据（分类 / 来源 / 计费 / 用途 / 标签），不覆盖用户已声明的值。"""
    out = dict(row)
    _check_request(out)
    source = _source_of(out)
    out["capability"] = _capability_of(out)
    out["source_kind"] = source
    out["billing"] = _billing_of(out, source)
    out.setdefault("credit_hint", "")
    # 动作契约：内置 ComfyUI 先套能力画像（`workflows/_spec/capability_profiles.json`），
    # 画像里没有的按工作流契约推断；之后 `capabilities.ops` 优先，没有才按分类推导，
    # 并标 `ops_source`（user / profile / contract / derived）让界面能说清这句话从哪来。
    # 声明优先还体现在分类上：动作是事实，`capability` 只是标签，两者不一致时跟动作走。
    try:
        profile_info = capability_profile.apply(out)
    except Exception as err:  # noqa: BLE001 - 画像坏了只该少一条声明，不该让整个目录 500
        diag.note("gen_catalog.capability_profile", err, str(out.get("id") or ""))
        profile_info = None
    capability_mod.attach(out)
    # 领域口径（图片 / 文本 / 视频 / 音频 / 多模态）也挂上去：画布模型菜单、应用库、
    # 接入页都对同一个字段说话，前端不必各推一遍「这个模型算什么类型」。
    domains.attach(out)
    # 用途放在动作之后：purpose 是「模型选择器里的分组」，分组应该跟着动作走。
    # 先按名字猜的话，「H3 多参参考生视频」会被归到 general，用户找不到。
    purpose = _video_purpose(out)
    if purpose:
        out["purpose"] = purpose
    if profile_info:
        out["capability_profile"] = profile_info.get("profile") or ""
        if profile_info.get("note"):
            out["capability_note"] = profile_info["note"]
    # 中文名一并给出：前端不许再抄一份 op 名 → 中文名的表，否则加一个动作就得改两处。
    out["ops_label"] = [ops_def.label_of(op) for op in out.get("ops") or []]
    role_names = list(((out.get("capabilities") or {}).get("roles") or {}).keys())
    if role_names:
        out["role_labels"] = {role: ops_def.ROLE_LABELS.get(role, role) for role in role_names}
    if out.get("ops_declared"):
        declared_cap = ops_def.capability_of(out.get("ops") or [])
        if declared_cap and declared_cap != out["capability"]:
            out["capability"] = declared_cap
    label = (provider_of(str(out.get("provider") or "")) or {}).get("label")
    if not label and source == "external":
        try:
            from . import external_api
            label = (external_api.provider_of(str(out.get("provider") or "")) or {}).get("label")
        except Exception:  # noqa: BLE001 - 元数据缺失不该让目录失败
            label = None
    pid = str(out.get("provider") or "")
    # 厂商口径（应用库 / 应用页 / 画布共用）：vendor 是稳定键（筛选、配色用），
    # vendor_label 是给人看的品牌名。provider_label 保留但归一到品牌名——
    # 以前会原样露出小写 id，用户在三处看到三种写法（2026-11-16）。
    out["vendor"] = pid.lower()
    out["vendor_label"] = str(VENDOR_LABELS.get(pid.lower()) or label or "")
    out["provider_label"] = out["vendor_label"] or pid
    # 云端 / 外部模型卡预检：provider 的 key 没配就标 needs_config，
    # 前端不用一个个点进去试错才知道「这个点开必失败」。
    if source in ("cloud", "external") and out.get("protocol_v2"):
        # 「模型接入」的行自带 needs_config（provider_store 按 Key 能否解析算出来的）。
        # 这里下面那份 provider 清单是 gen_providers.json，与 providers.json 不是一份数据，
        # 拿它判断只会把「配了 Key 的连接」又标回 needs_config。
        pass
    elif source in ("cloud", "external"):
        prov = provider_of(str(out.get("provider") or ""))
        if prov is None and source == "external":
            try:
                from . import external_api
                prov = external_api.provider_of(str(out.get("provider") or ""))
            except Exception:  # noqa: BLE001 - 元数据缺失不该让目录失败
                prov = None
        if prov is None:
            # 外部模型连 provider 记录都没有（多半是直接往目录里塞了模型，
            # 或服务商被删了）：同样按「没配」处理，别在候选里装成可用。
            out["needs_config"] = source == "external"
        else:
            out["needs_config"] = prov.get("configured") is False
    return out


# 粗粒度分类（与 `_capability_of` 同一套词）。`kind` 是细分值
# （video-h3 / video-generic / image / upscale / audio），而调用方——尤其是外部
# agent 与 MCP 客户端——嘴里说的是「视频模型」，`kind=video` 精确匹配会返回 0 条。
KIND_ALIASES = ("image", "video", "audio", "text", "multimodal")


def _filter_kind(rows: list[dict], kind: str) -> list[dict]:
    """kind 过滤：精确匹配优先，为空时才按 capability 归一。

    为什么先精确再回退、而不是取并集：`kind=image` 一直是精确语义
    （`canvas_ui.spec()` 的 image_rows 用它取画幅枚举），把 upscale 这类
    capability=image 的模板并进来会污染画幅档位。只有**精确匹配为空**时才
    当作粗粒度别名解释——`video` 因此能拿到 video-h3/video-generic，
    而 `image` / `video-h3` 的老口径一个字节都不变。
    """
    want = str(kind or "").strip()
    exact = [row for row in rows if str(row.get("kind") or "") == want]
    if exact or want not in KIND_ALIASES:
        return exact
    return [row for row in rows if str(row.get("capability") or "") == want]


def models(kind: str = "", provider: str = "", capability: str = "",
           source_kind: str = "", billing: str = "", purpose: str = "",
           include_hidden: bool = False) -> list[dict]:
    """统一目录（带缓存）：数据源没变就直接给上一次的结果。

    为什么必须缓存：这里是全站最热的调用 —— 画布启动的 `/api/canvas/resources/ui`
    一次要构建 12 遍目录（video_rows / image_rows / 四个 default_model() /
    anchor_tool()，每个 default_model 还会经 default_for_kind → builtin_items 再
    走两遍）。单次构建 40-60ms，乘 12 就是用户感觉到的「打开画布要等一秒」，
    而这 12 次读的是同一批文件、算出的是同一份结果。

    失效靠签名而不是时间：`_sources_sig()` 只 stat 数据源文件的 mtime/size，
    改配置/导入模型/改能力画像都会立刻反映，不重启、也不需要各处记得调失效钩子。
    拿不到 shell 的那种极端情况（同一纳秒内连写两次）有 `invalidate()` 兜底。

    返回值是深拷贝：调用方（gen_api 的 deepcopy 改写、workflow_registry 的标注）
    历来可以随意改自己拿到的行，共享缓存对象会让这种改法互相污染。
    """
    sig = _sources_sig()
    with _MODELS_LOCK:
        if _MODELS_CACHE["sig"] == sig:
            cached = _MODELS_CACHE["rows"]
        else:
            cached = _build_models()
            _MODELS_CACHE["sig"], _MODELS_CACHE["rows"] = sig, cached
    # 深拷贝放在锁外：一次目录重建只有一次，但命中后每个请求都要拷一份，
    # 拷 26 行约 1ms —— 卡在锁内的话，10 个并发请求就变成排队 10ms，
    # 而画布启动一口气要调 12 次。锁里只做「取引用」这一件事。
    rows = copy.deepcopy(cached)
    # 「隐藏内置 / 云端」只从目录列表里摘掉，资产本身仍可按 id 解析：老画布上
    # 绑着 customModel 的引用、提交生成时的 model_of 都不能因为隐藏而 404。
    if not include_hidden:
        from . import workflow_registry  # 延迟导入：注册表反向读本模块
        hidden = workflow_registry.hidden_ids()
        if hidden:
            rows = [row for row in rows if str(row.get("id")) not in hidden]
    if kind:
        rows = _filter_kind(rows, kind)
    if provider:
        rows = [row for row in rows if row.get("provider") == provider]
    if capability:
        rows = [row for row in rows if row.get("capability") == capability]
    if source_kind:
        rows = [row for row in rows if row.get("source_kind") == source_kind]
    if billing:
        rows = [row for row in rows if row.get("billing") == billing]
    if purpose:
        rows = [row for row in rows if row.get("purpose") == purpose]
    return rows


# 目录缓存：按「数据源签名」失效，见 models() 的说明。
_MODELS_LOCK = threading.Lock()
_MODELS_CACHE: dict[str, Any] = {"sig": None, "rows": []}


def _source_paths() -> list:
    """目录会读到的全部数据源文件。

    漏列一个的后果是「改完不生效」（比慢更难查），所以宁可多列：这些文件一次
    全 stat 也只要几十微秒，而漏掉的那个会变成用户报的「我明明改了默认模型」。
    """
    from . import provider_store, workflow_registry
    paths = [config.GEN_CATALOG_FILE, config.EXTERNAL_MODELS_FILE,
             provider_store.path(), workflow_builtin.spec_path(),
             capability_profile.spec_path()]
    try:
        paths.append(workflow_registry._file())
    except Exception:  # noqa: BLE001 - 取不到路径只是少一个失效条件，不该让目录 500
        pass
    return paths


def _sources_sig() -> tuple:
    """数据源签名：只 stat，不读内容。约 30μs，比重建一次目录便宜三个数量级。"""
    sig = []
    for path in _source_paths():
        try:
            st = path.stat()
            sig.append((st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append((0, 0))
    return tuple(sig)


def invalidate() -> None:
    """手动失效：给「同一纳秒内连写两次同一文件」这种 mtime 不变的情况兜底。"""
    with _MODELS_LOCK:
        _MODELS_CACHE["sig"] = None
        _MODELS_CACHE["rows"] = []


def _build_models() -> list[dict]:
    """重建目录全集：不过滤 kind / hidden（那两件事随请求变，放在 models() 里）。"""
    raw = _read_json(config.GEN_CATALOG_FILE, {})
    extra = raw.get("models") if isinstance(raw, dict) else None
    # 外部 API 注册的模型并入统一目录（延迟导入：external_api 反向读 config）
    try:
        from . import external_api
        external = external_api.models()
    except Exception as exc:  # noqa: BLE001 - 坏配置不该让整个目录 500
        diag.note("gen_catalog.external", exc)
        external = []
    # 「模型接入」页登记的连接与模型也进同一份目录：那是模型与协议的唯一写入口，
    # 登记完在画布/应用里看不到就等于没登记。执行侧靠条目的 protocol_v2 认路。
    try:
        from . import provider_store
        registered = provider_store.gen_models()
    except Exception as exc:  # noqa: BLE001 - 同上，坏 providers.json 不让目录 500
        diag.note("gen_catalog.provider_store", exc)
        registered = []
    # 内置模板先入表（`data/gen_catalog.json` 能按 id 覆盖它的门面），再整表重排：
    # 非内置在前、内置在后。目录里「没写 default 就取第一条」这条兜底应该让用户自己
    # 接入的模型优先 —— 内置是补位，不是抢位（要当默认就在清单里写 default:true）。
    # 排序是稳定的，各自内部顺序不变（内置之间按清单顺序排）。
    rows = _merge(workflow_builtin.apps() + CATALOG + external + registered,
                  extra if isinstance(extra, list) else [])
    rows.sort(key=lambda row: 1 if str(row.get("source_kind") or "") == "builtin" else 0)
    # 插件停用 / 卸载时只把条目标记 enabled=False（不删文件，R2）；带归属的条目
    # 在这里统一挡掉，/api/gen/models、/api/apps 与画布选模型就都看不到它。
    # 不带归属的 disabled 条目是老语义（应用页仍显示，只是标灰），保持原样。
    return [enrich(row) for row in rows
            if not (row.get("owner_appid") and row.get("enabled") is False)]


def model(model_id: str) -> Optional[dict]:
    """按 id 或别名解析一条模型。别名是给画布用的短名（krea2 → img/krea2-t2i）。

    画布节点里存的是 `imageModel: "krea2"` 这种短名，目录 id 却是 `img/krea2-t2i`。
    以前两套名字各走各的，资源层查模型永远是 None，能力校验全是空转。
    """
    wanted = str(model_id or "").strip()
    if not wanted:
        return None
    rows = models(include_hidden=True)
    # 按 id 解析必须能找到被隐藏的条目：老画布的绑定 / 任务提交仍要跑得通
    for row in rows:
        if row.get("id") == wanted:
            return row
    for row in rows:
        if wanted in (row.get("aliases") or []):
            return row
    # 画布节点存的短名还可能是「目录 id 去掉命名空间」的尾巴（krea2-hq ← custom/krea2-hq）：
    # tools 接口下发 key 时就是这么切的，解析器认不回同一批字符串就是自打嘴 ——
    # 节点存什么、接口给什么，两边必须对得上（2026-11-14 用户截图：满屏红色 tool_unknown）。
    # 命名空间本身有区分度（custom/img/h3/up），只按尾巴匹配不会串。
    for row in rows:
        parts = str(row.get("id") or "").split("/", 1)
        if len(parts) == 2 and parts[1] and parts[1] == wanted:
            return row
    return None


def by_workflow(name: str) -> Optional[dict]:
    """按工作流文件名反查目录条目：画布视频节点存的就是文件名。"""
    wanted = str(name or "").strip().lstrip("/")
    if not wanted:
        return None
    for row in models(include_hidden=True):
        if str(row.get("workflow") or "").lstrip("/") == wanted:
            return row
    return None


def h3_models() -> list[dict]:
    return models(kind="video-h3")


def default_model(kind: str) -> Optional[dict]:
    """注册表优先：用户在配置页选的默认工作流覆盖目录里的 `default` 标记。

    注册表读不到（旧数据 / 空槽）就退回原逻辑，保证老画布与生成链路不受影响。
    内置清单（builtin_apps）的 default 只是兜底：用户自己上传/配置的条目
    （哪怕没标 default）压过内置的默认位——内置模板是随仓库分发的门面，
    用户本地装好的才是真的能跑的那条。
    """
    rows = models(kind=kind)
    from . import workflow_registry  # 延迟导入：注册表反向读 gen_catalog.models()
    preferred = workflow_registry.default_for_kind(kind)
    if preferred:
        hit = next((row for row in rows if row.get("id") == preferred), None)
        if hit:
            return hit
    mine = [row for row in rows if str(row.get("source_kind") or "") != "builtin"]
    for row in mine:
        if row.get("default"):
            return row
    if mine:
        return mine[0]
    for row in rows:
        if row.get("default"):
            return row
    return rows[0] if rows else None


def video_presets() -> dict:
    """统一视频模型选择器的数据源：先按用途分组、再按来源分节。

    - 排除 `upscale`（放大是后处理，不是生成）；
    - 每个用途里按「本地免费 → 云端需积分 → 外部 API」排序，一眼看出代价；
    - 带 `default`（当前全局默认视频工作流）与 `recommended`（每组首个）标记；
    - 前端（画布 modelPill / 设置页 / 应用库）都读这一份，不再各维护一套下拉。
    """
    from . import workflow_registry  # 延迟导入：注册表反向读 models()
    rows = [r for r in models(capability="video") if r.get("kind") != "upscale"]
    # 能力矩阵里用户选的默认视频工作流（video-h3）；没有就退目录 default 标记
    preferred = ""
    try:
        preferred = str(workflow_registry.default_for_kind("video-h3") or "")
    except Exception:  # noqa: BLE001 - 旧数据不该让选择器 500
        preferred = ""
    if not preferred:
        hit = next((r for r in rows if r.get("default")), None)
        preferred = str((hit or {}).get("id") or "")

    # 排序口径（v2.2）：自制应用永远排在内置/云端之后，插件应用再排最后。
    # 这样「组内首个=推荐」不会让刚导入的应用抢掉内置模型的推荐位。
    SOURCE_ORDER = {"builtin": 0, "local": 1, "cloud": 2, "imported": 3,
                    "external": 4, "plugin": 5}

    def _brief(r: dict) -> dict:
        return {
            "id": str(r.get("id") or ""),
            "label": str(r.get("label") or r.get("id") or ""),
            # 卡片 / 胶囊用的短名：画布不自己维护一份「单采 1.0MP」这样的文案
            "short": str(r.get("short") or ""),
            "description": str(r.get("note") or r.get("description") or ""),
            "purpose": str(r.get("purpose") or "general"),
            "source_kind": str(r.get("source_kind") or ""),
            "plugin": bool(r.get("owner_appid")),
            "provider": str(r.get("provider") or ""),
            "provider_label": str(r.get("provider_label") or ""),
            "billing": str(r.get("billing") or "unknown"),
            "credit_hint": str(r.get("credit_hint") or ""),
            "kind": str(r.get("kind") or ""),
            "mode": str(r.get("mode") or ""),
            "workflow": str(r.get("workflow") or ""),
            # 本地 H3 模型选中后写节点 n.workflow；云端/外部走 n.customModel
            "local": str(r.get("source_kind") or "") in ("builtin", "local", "imported"),
            "params_count": len(r.get("params") or {}),
            "default": str(r.get("id") or "") == preferred,
        }

    groups = []
    for spec in VIDEO_PURPOSES:
        items = [_brief(r) for r in rows if str(r.get("purpose") or "general") == spec["id"]]
        # 插件应用在 _brief 里标了 plugin（source_kind 仍是 imported），按 plugin 位次排
        items.sort(key=lambda x: (SOURCE_ORDER.get("plugin" if x.get("plugin")
                                                    else x["source_kind"], 9), x["label"]))
        # 组内首个标推荐；当前默认所在组额外置顶该模型，且默认项也算推荐
        for i, item in enumerate(items):
            item["recommended"] = (i == 0) or bool(item["default"])
        if any(item["default"] for item in items):
            items.sort(key=lambda x: (not x["default"], not x["recommended"]))
        groups.append({**spec, "models": items, "count": len(items)})
    return {
        "purposes": VIDEO_PURPOSES,
        "groups": groups,
        "default_id": preferred,
        "totals": {"models": len(rows),
                   "by_purpose": {g["id"]: g["count"] for g in groups},
                   "by_source": {s: sum(1 for r in rows if r.get("source_kind") == s)
                                 for s in SOURCE_ORDER}},
    }
