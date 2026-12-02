# -*- coding: utf-8 -*-
"""统一生成编排：目录 / provider 路由 / 提交（不含 HTTP，路由见 routes_gen）。

提交有两种形态，落在同一张任务表：
  1. 旧格式（画布 inline）：`{workflow_json, params, type, snapshot}`
     —— 原样交给 tasks.submit，前端一行不改也能继续出片。
  2. 新格式（窄接口）：`{model_id, prompt, params, refs, snapshot}`
     —— 按 `gen_catalog` 找到 provider：h3 → 引擎组装，模型接入登记的厂商 →
        protocol-v2 协议渲染，comfy-local → 本地工作流（需给 params 节点补丁或
        vars 标准变量）。

边界：本模块不碰 ComfyUI 与 HTTP，只做「把请求变成任务请求」的判断。
"""
from __future__ import annotations

import copy
import json
from functools import lru_cache
from typing import Any, Optional

from . import (anchor_overlap, comfy, config, diag, gen_catalog, gen_resolutions,
               gen_semantic, h3_engine, param_studio, prompt_refs, tasks, workflow_spec)
from .h3_engine import refs as h3_refs
from .h3_engine import seed as h3_seed

# 旧格式的最小特征：带了工作流名/内联图，且没有 model_id
LEGACY_KEYS = ("workflow_json", "workflow")
# 双输出模板的「输出路数」选择（不是契约变量：它裁的是整条支路，不写节点字段）
PARAM_ROUTE = "output_route"
# 目录里没声明提示词时补的最小声明：应用页据此渲染主提示词框
PROMPT_DECL = {"label": "提示词", "type": "text", "default": "",
               "hint": "主提示词，与画布/外部脚本共用顶层 prompt"}
OUTPUT_KINDS = ("image", "video", "audio")
SLOT_BUCKETS = ("images", "videos", "audios")
# v1 契约派生的素材字段（如 c_image）没有 kind=slot，只能靠节点输入名兜底
SLOT_INPUT_NAMES = {"image", "images", "file", "files", "audio", "audios",
                    "video", "videos", "src_audio", "src_image", "src_video"}


class GenError(ValueError):
    """请求不合法（参数 / 模型 / provider 状态）。路由层统一转 400。"""


def providers() -> dict:
    from . import external_api  # 延迟导入：外部 provider 单独注册
    rows = gen_catalog.providers()
    # 地址回显以「现在实际要打的那台」为准：插件设置里换过端口、换过机器之后，
    # config.COMFY_URL 只是进程启动时的快照。回显快照会出现「页面说 8189、
    # 实际跑在 8188」这种自相矛盾的状态，排查时最容易被它带偏。
    base = config.COMFY_URL
    try:
        from . import channel_plugins
        base = str(channel_plugins.resolve().get("base") or base)
    except Exception:  # noqa: BLE001 - 插件没装好时回落到启动快照
        base = config.COMFY_URL
    for row in rows:
        if row.get("id") == "comfy-local":
            row["base"] = base
        row.setdefault("billing", "free" if row.get("id") in ("h3", "comfy-local") else "credits")
        row.setdefault("source_kind", "builtin" if row.get("id") == "h3" else
                       ("local" if row.get("id") == "comfy-local" else "cloud"))
    # 外部 API provider 也在总清单里露面（带计费口径），key 只回显配没配
    for ext in external_api.providers():
        if not any(r.get("id") == ext.get("id") for r in rows):
            rows.append({**ext, "billing": "credits", "source_kind": "external",
                         "adapter": "external_api", "enabled": True})
    return {"providers": rows, "generation": bool(config.GENERATION_ENABLED),
            "comfy_url": base}


def video_presets() -> dict:
    """统一视频模型选择器：按用途分组、按来源分节、带默认/计费/推荐。"""
    return gen_catalog.video_presets()


def models(kind: str = "", provider: str = "", tag: str = "", detail: bool = False,
           capability: str = "", source_kind: str = "", billing: str = "",
           purpose: str = "", include_hidden: bool = False) -> dict:
    from . import workflow_registry  # 延迟导入：注册表反向读 gen_catalog.models()
    promoted = workflow_registry.promoted_ids()
    rows = []
    for model in gen_catalog.models(kind=kind, provider=provider,
                                    capability=capability, source_kind=source_kind,
                                    billing=billing, purpose=purpose,
                                    include_hidden=include_hidden):
        if tag and tag not in (model.get("tags") or []):
            continue
        row = copy.deepcopy(model)
        row["narrow"] = _narrow_mode(row)
        # 上传条目的能力不再只有 {"imported": true}：参考槽上限与可调参数从
        # request 声明推出来，画布/应用页按同一套能力位渲染，不再分内外两等。
        req = row.get("request") or {}
        if isinstance(req, dict) and (row.get("capabilities") or {}).get("imported"):
            caps = dict(row.get("capabilities") or {})
            limits = {str(name)[:-1]: int(spec.get("max") or 0)
                      for name, spec in (req.get("refs") or {}).items()
                      if isinstance(spec, dict) and spec.get("max")}
            if limits:
                caps["limits"] = limits
            caps["exposed"] = [str(key) for key in (req.get("params") or {})]
            row["capabilities"] = caps
        # 图片 / 视频 / 音频的产物格式不同：目录先说清楚输出类型与真实素材槽，
        # 前端按声明分类渲染，不再猜槽名（猜错一个字提交必 400）。
        row["output_kind"] = _output_kind(row)
        _attach_slots(row)
        _attach_writes(row)
        # 分辨率下拉按契约能力挂：H3 展开成画幅+MP、生图展开成宽高、编辑只给 MP，
        # 没契约的老模板走 EmptyLatentImage 节点补丁；不支持的只留说明不显示控件。
        entries = (_spec_entries(str(row.get("workflow") or ""))
                   if row.get("provider") in gen_resolutions.LOCAL_PROVIDERS else None)
        # 设计器保存过的契约（带 ui 段）接管面板：开放哪些、叫什么、怎么分组由它说了算
        panel = (param_studio.model_panel(str(row.get("workflow") or ""))
                 if row.get("provider") in gen_resolutions.LOCAL_PROVIDERS else None)
        if panel:
            row["params"] = panel["params"]
            row["panel"] = panel["panel"]
        _prune_unknown_params(row, entries)
        _restore_missing_contract_params(row, entries)
        gen_resolutions.attach(row, entries)
        _attach_output_routes(row)
        _attach_template_values(row, entries)
        # H3 / 生图老模板的目录里只写了数字参数，没写 prompt：应用页会把提示词框整个
        # 隐藏，结果 H3 提交必 400「提示词是空的」、生图一直用模板默认词。按契约或
        # 工作流里真实存在的正向文本节点补一条声明，不改模板、不改基线参数值。
        if row.get("provider") in gen_resolutions.LOCAL_PROVIDERS:
            params = row.get("params")
            if not isinstance(params, dict):
                params = {}
                row["params"] = params
            if "prompt" not in params and (
                    (entries and "prompt" in entries)
                    or (entries is None and row["output_kind"] in ("image", "video")
                        and gen_semantic.has_prompt(str(row.get("workflow") or "")))):
                params["prompt"] = dict(PROMPT_DECL)
        if detail and row.get("provider") == "h3":
            try:
                row["capabilities"] = {**row.get("capabilities", {}),
                                       **h3_engine.describe(str(row["id"]))}
            except h3_engine.EngineError:
                row["capabilities"] = row.get("capabilities") or {}
        row["promoted"] = str(row.get("id") or "") in promoted
        rows.append(row)
    return {"models": rows, "total": len(rows)}


def _prune_unknown_params(row: dict, entries: Optional[dict]) -> None:
    """目录声明了契约不认的参数 → 在这里摘掉并留痕。

    以前只在提交时才发现（`不支持参数 strength`），用户看到的是一个必 400 的控件；
    现在宁可少一个旋钮，也不让应用页把一个模板根本不存在的参数渲染出来。
    放行三类：`resolution`（目录统一挂的尺寸档）、`output_route`（一采/二采的输出路，
    提交时由 _local_request 单独挑出来，不参与契约校验）、纯数字节点号与 `节点.字段`
    （节点补丁写法，本来就不进契约）。

    只管 comfy-local：h3 的参数是引擎自己的（时长/画幅由 h3_engine 吃），不在契约里，
    拿契约去剪会把视频模型的面板剪空。
    AI 应用（插件/应用工厂导入的 `app` 声明、带 owner_appid 的条目）同理不管：
    它的 params 是应用自己公开的出入参（negative_prompt / lora 这类），
    由插件执行器消费，不经过 _local_request 的契约校验。
    """
    params = row.get("params")
    if str(row.get("provider") or "") != "comfy-local":
        return
    if row.get("app") or row.get("owner_appid"):
        return
    if not entries or not isinstance(params, dict):
        return
    unknown = [str(key) for key in params
               if str(key) not in ("resolution", PARAM_ROUTE)
               and not str(key).isdigit() and "." not in str(key)
               and str(key) not in entries]
    for key in unknown:
        params.pop(key, None)
    if unknown:
        diag.note("gen_catalog.params_drift", ValueError("契约里没有这些参数"),
                  detail=f"{row.get('id')}: {', '.join(sorted(unknown))}")


def _attach_output_routes(row: dict) -> None:
    """识别「一采直出 + 二采精修」这类双结果路，给用户一个明确的选择。

    以前两条路都执行、都出图，用户既不知道为什么一次跑出两张，也没法关掉二采。
    这里只加一个「输出」下拉；真正裁剪节点图在 workflows.build_workflow 里做。
    """
    name = str(row.get("workflow") or "")
    if not name or str(row.get("provider") or "") not in gen_resolutions.LOCAL_PROVIDERS:
        return
    try:
        from . import workflow_probe, workflows

        graph = workflows.load(name)
        routes = workflow_probe.output_routes(graph)
        options = workflow_probe.route_modes(routes)
    except Exception:  # noqa: BLE001 - 打不开模板就当作单路，不阻塞目录
        return
    row["output_routes"] = {"routes": routes, "options": options}
    if len(options) < 2:
        return
    params = row.get("params")
    if not isinstance(params, dict):
        params = {}
        row["params"] = params
    params[PARAM_ROUTE] = {
        "label": "输出", "type": "select", "group": "output", "options": options,
        "default": "both",
        "hint": "这份工作流有两路结果；选「关闭二采」会把二采及其独有节点整条裁掉，"
                "真正省下一次采样，而不只是少显示一张图",
    }


def _output_kind(model: dict) -> str:
    """产物类型：目录 mode 优先，其次按 kind 兜底（upscale / video-generic 等）。"""
    mode = str(model.get("mode") or "").lower()
    if mode in OUTPUT_KINDS:
        return mode
    kind = str(model.get("kind") or "").lower()
    if "video" in kind:
        return "video"
    if "audio" in kind:
        return "audio"
    return "image"


def _attach_writes(row: dict) -> None:
    """这条模板到底能写哪些画布值 —— `request.params` 的键名。

    画布上摆一颗「比例 / 清晰度 / 时长」控件，前提是它能落进工作流；
    没有落点的开关改了不生效，比不显示更糟（用户以为调过了）。
    所以能力面只认 request.params，不认 `params` 的声明：
    声明是「这个工作流有这个变量」，落点是「画布这一侧真能送到它手上」。
    """
    req = row.get("request")
    if not isinstance(req, dict):
        return
    params = req.get("params")
    if not isinstance(params, dict):
        return
    writes = sorted({str(key) for key, dst in params.items() if str(dst or "").strip()})
    if writes:
        row["writes"] = writes


def _attach_slots(row: dict) -> None:
    """本地工作流按契约补齐 inputs[bucket].slots。

    h3 由引擎按 refs 顺序组装，目录不带 slots（前端提交也不带 slot）；
    本地无契约模板 slots=[] + slot_mode=none，前端不渲染上传区，避免提交必失败。
    """
    if row.get("provider") != "comfy-local":
        return
    inputs = row.get("inputs")
    if not isinstance(inputs, dict) or not inputs:
        return
    entries = _spec_entries(str(row.get("workflow") or ""))
    for bucket in SLOT_BUCKETS:
        decl = inputs.get(bucket)
        if not isinstance(decl, dict):
            continue
        if isinstance(decl.get("slots"), list) and decl["slots"]:
            decl.setdefault("slot_mode", "declared")
            continue
        limit = int(decl.get("max") or 0)
        decl["slots"] = _contract_slots(entries, bucket, limit)
        decl["slot_mode"] = "contract" if decl["slots"] else "none"


def _contract_slots(entries: Optional[dict], bucket: str, limit: int) -> list[str]:
    """某类素材能落到哪些槽：编号槽/语义槽优先，v1 派生的 c_image 之类再兜底。"""
    if not entries:
        return []
    slots = _slot_candidates(entries, bucket)
    if not slots:
        word = bucket[:-1]      # images → image
        slots = sorted(name for name, entry in entries.items()
                       if (entry.get("kind") == "slot"
                           or str(entry.get("input") or "") in SLOT_INPUT_NAMES)
                       and word in str(name).lower())
    return slots[:limit] if limit > 0 else slots


def _narrow_mode(model: dict) -> str:
    provider = str(model.get("provider") or "")
    if provider == "h3":
        return "engine"
    if provider == "external" or str(model.get("source_kind") or "") == "external":
        return "cloud"
    return "params"   # 本地通用工作流：窄接口里要带 params（节点补丁）或 vars


def _provider_of(model: dict) -> dict:
    mid = str(model.get("id") or "")
    # 模型接入表（protocol v2）里登记的模型：连接就是 provider，凭据在 secrets_store
    if model.get("protocol_v2") or (model.get("capabilities") or {}).get("protocol_v2"):
        from . import provider_store
        raw = provider_store.provider_of(str(model.get("provider") or ""))
        if not raw:
            raise GenError(f"模型 {mid} 的连接已不在「模型接入」里，去那一页重新登记或删掉这个模型")
        if raw.get("enabled") is False:
            raise GenError(f"连接已停用：{raw.get('label') or raw.get('id')}")
        return {"id": str(raw.get("id")), "label": str(raw.get("label") or raw.get("id")),
                "enabled": True, "configured": provider_store.has_key(raw)}
    # 外部 API 模型：provider 在 external_models.json 里注册，不走内置 provider 清单
    if str(model.get("source_kind") or "") == "external" or \
            (model.get("capabilities") or {}).get("external"):
        from . import external_api
        raw = external_api.provider_of(str(model.get("provider") or ""))
        env_name = str((raw or {}).get("auth_env") or "")
        if env_name and not __import__("os").getenv(env_name):
            raise GenError(f"外部 provider 未配置：请设置环境变量 {env_name} 后重启")
        return {"id": str(model.get("provider") or "external"), "label":
                str((raw or {}).get("label") or model.get("provider") or "外部 API"),
                "enabled": True, "configured": True}
    pid = str(model.get("provider") or "")
    provider = gen_catalog.provider_of(pid)
    if not provider:
        raise GenError(f"模型 {mid} 的 provider 不在清单里")
    if not provider.get("enabled", True):
        raise GenError(f"provider 已停用：{provider.get('label') or provider.get('id')}")
    return provider


def _adopt_refs(payload: dict) -> dict:
    """把 refs 里的「库外磁盘路径」收编进 assets/input，别等到执行器才说读不到。

    直接传桌面/剪贴板那种绝对路径时，解析器只认 /assets 与 ComfyUI 文件名，
    任务会一路走到提交才报「参考素材读不到本地文件」——放到云端更该拒绝读本机路径。
    在入口统一转一次，三条链路（本地 / 云端 / 外部）就都拿到库内引用了。
    """
    refs = payload.get("refs")
    if not isinstance(refs, dict):
        return payload
    from . import media
    adopted: dict[str, object] = {}
    buckets = ("images", "videos", "audios")
    for kind in buckets:
        rows = []
        for item in refs.get(kind) or []:
            if isinstance(item, str):
                rows.append(media.adopt_file(item))
            elif isinstance(item, dict):
                row = dict(item)
                for key in ("url", "path", "name"):
                    if isinstance(row.get(key), str) and row.get(key):
                        row[key] = media.adopt_file(row[key])
                rows.append(row)
            else:
                rows.append(item)
        adopted[kind] = rows
    # 单值素材（接续源 `context_video`、口型驱动 `drive_audio`）不是数组。
    # 早先这里只重建三个数组桶、其余键整块丢掉：窄接口带接续源提交时会一路走到
    # 契约校验才报「缺少必填参数 context_video」，看起来像模板没暴露，实际是入参
    # 在入口被吃掉了。除三个桶以外的键原样带过去，字符串同样做一次收编。
    for key, value in refs.items():
        if key in buckets or value in (None, ""):
            continue
        adopted[key] = media.adopt_file(value) if isinstance(value, str) else value
    return {**payload, "refs": adopted}


def _protocol_request(model: dict, payload: dict) -> dict:
    """模型接入（protocol v2）：请求体由协议模板渲染，执行侧交给 model_protocol.run。

    与 `_external_request` 的区别只在 `provider` 这个路由标记——它决定 tasks 走哪条
    执行路径。老外部适配器读 `external_models.json`，这条读 `providers.json`。
    """
    refs = payload.get("refs") if isinstance(payload.get("refs"), dict) else {}
    images = []
    for item in refs.get("images") or []:
        if isinstance(item, str):
            images.append(item)
        elif isinstance(item, dict):
            value = item.get("url") or item.get("path") or item.get("name")
            if value:
                images.append(str(value))
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
    return {
        "workflow_json": str(model.get("id") or ""),
        "type": "external",
        "provider": "protocol-v2",
        "provider_id": str(model.get("provider") or ""),
        "prompt": str(payload.get("prompt") or ""),
        "params": {"model": str(model.get("id") or ""), "values": params, "images": images},
        "snapshot": payload.get("snapshot") if isinstance(payload.get("snapshot"), dict) else {},
        "client_id": str(payload.get("client_id") or ""),
    }


def _external_request(model: dict, payload: dict) -> dict:
    """外部 REST 模型：请求体不带工作流，由通用适配器按注册映射拼。"""
    refs = payload.get("refs") if isinstance(payload.get("refs"), dict) else {}
    images = []
    for item in refs.get("images") or []:
        if isinstance(item, str):
            images.append(item)
        elif isinstance(item, dict):
            value = item.get("url") or item.get("path") or item.get("name")
            if value:
                images.append(str(value))
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
    return {
        "workflow_json": str(model.get("id") or ""),
        "type": "external",
        "provider": "external",
        "prompt": str(payload.get("prompt") or ""),
        "params": {"model": str(model.get("id") or ""), "values": params, "images": images},
        "snapshot": payload.get("snapshot") if isinstance(payload.get("snapshot"), dict) else {},
        "client_id": str(payload.get("client_id") or ""),
    }


def _spec_entries(workflow: str) -> Optional[dict]:
    """读契约里的参数表；没契约（或解析失败）返回 None，表示只按节点补丁走。"""
    try:
        spec = workflow_spec.load(workflow)
    except Exception:  # noqa: BLE001 - 契约缺失/损坏不该让提交打成 500，降级为无契约
        return None
    entries = spec.get("entries") or {}
    return entries or None


def _restore_missing_contract_params(row: dict, entries: Optional[dict]) -> None:
    """契约声明了但目录 params 漏了的参数 → 运行时补齐（防「假控件」的反面）。

    `_prune_unknown_params` 防的是「目录有、契约没有」——那种控件点了必 400；
    这里防相反方向：契约开放了能力（如 qwen21-edit 的 width/height），目录还没
    同步，前端就渲染不出控件，用户以为「比例没按指令执行」，其实是旋钮根本没出现。

    只补 comfy-local 且 request.params 里已写明落点的标准变量：有落点说明工作流
    真能接，不是猜的。补齐只作用于本次返回的 row，不回写 catalog —— 数据文件的
    同步由诊断日志提醒维护者，避免运行时偷偷改用户资产。
    """
    if str(row.get("provider") or "") != "comfy-local" or not entries:
        return
    if row.get("app") or row.get("owner_appid"):
        return
    params = row.get("params")
    if not isinstance(params, dict):
        params = {}
        row["params"] = params
    req = row.get("request") or {}
    req_params = req.get("params") if isinstance(req, dict) else None
    if not isinstance(req_params, dict):
        return
    added = []
    for name, at in req_params.items():
        if name in ("source", PARAM_ROUTE) or name in params:
            continue
        if str(name).isdigit() or "." in str(name):
            continue  # 节点补丁写法，不走契约变量表
        if str(name) not in entries:
            continue  # 契约真没有：交给 prune 那条路，这里不臆造
        # 从契约拿默认值/标签，拿不到就退通用声明
        decl = dict(entries.get(str(name)) or {})
        label = decl.get("label") or str(name)
        params[str(name)] = {"label": label, "type": "number",
                             "default": decl.get("default", 0)}
        added.append(str(name))
    if added:
        diag.note("gen_catalog.params_lag", ValueError("契约已声明但目录未同步"),
                  detail=f"{row.get('id')}: {', '.join(sorted(added))}")


@lru_cache(maxsize=64)
def _template_values(workflow: str) -> dict[tuple[str, str], Any]:
    """模板里每个节点字段的当前值，只读缓存。"""
    if not workflow:
        return {}
    try:
        from .workflows import path_of

        with open(path_of(workflow), "r", encoding="utf-8") as handle:
            data = json.load(handle) or {}
    except Exception:  # noqa: BLE001 - 模板缺失/损坏时只是拿不到预填值
        return {}
    values: dict[tuple[str, str], Any] = {}
    for node_id, node in (data.items() if isinstance(data, dict) else []):
        if not isinstance(node, dict):
            continue
        for name, value in (node.get("inputs") or {}).items():
            values[(str(node_id), str(name))] = value
    return values


def _attach_template_values(row: dict, entries: Optional[dict]) -> None:
    """把模板里各参数的真实当前值挂到声明上（只读，不参与提交）。

    seed 在目录里只有「-1 = 每次随机」，但模板本身往往写着一个固定种子。
    应用页据此把种子框预填成模板值：点一下生成就复现 ComfyUI 里那张，
    想换一张点旁边的「随机」。`default` 保持随机语义不动——它仍是后端
    在用户没填时的兜底。
    """
    params = row.get("params")
    if not entries or not isinstance(params, dict):
        return
    values = _template_values(str(row.get("workflow") or ""))
    if not values:
        return
    for name, decl in params.items():
        if not isinstance(decl, dict) or decl.get("default_overridden"):
            continue
        entry = entries.get(name) or {}
        key = (str(entry.get("node") or ""), str(entry.get("input") or ""))
        if key[0] and key[1] and key in values:
            decl["template"] = values[key]


def _label(model: dict) -> str:
    return str(model.get("label") or model.get("id") or "")


def _slot_candidates(entries: dict, bucket: str) -> list[str]:
    """某类素材能落在哪些槽：顺序 = 契约声明顺序（唯一真源在 workflow_spec）。"""
    return workflow_spec.slot_order(entries, bucket)


REF_KEYS = {"context_video": "video", "drive_audio": "audio"}
# 与契约槽位共用一份定义：两处各写一份，改一处忘一处就会「目录说吃 3 张、
# 提交按 2 个槽算」这种静默错位。
SINGLE_VARS = workflow_spec.SINGLE_SLOT_VARS


def _assign_refs(entries: dict, payload: dict, variables: dict) -> None:
    """refs → 契约里的素材槽（会先把 URL/路径上传到 ComfyUI input）。

    槽位清单必须和目录侧 `_contract_slots` 同源：编号槽/语义槽之外，v1 反推
    出来的 c_image 这类 custom 条目也能兜底当槽——否则目录广告 slots=['c_image']、
    提交却按 0 个算，裸 URL（不带显式 slot）的报文必挂「最多 0 条」。
    """
    refs = payload.get("refs") or {}
    if not isinstance(refs, dict):
        raise GenError("refs 必须是对象：{images: [], videos: [], audios: []}")
    for bucket in ("images", "videos", "audios"):
        items = refs.get(bucket) or []
        if not isinstance(items, list):
            raise GenError(f"refs.{bucket} 必须是数组")
        slots = _contract_slots(entries, bucket, 0)
        for index, item in enumerate(items):
            explicit = str(item.get("slot") or "").strip() if isinstance(item, dict) else ""
            if explicit:
                if explicit not in entries:
                    raise GenError(f"契约里没有素材槽 {explicit}；可用：{', '.join(slots) or '无'}")
                slot = explicit
            else:
                if index >= len(slots):
                    raise GenError(f"{bucket} 最多 {len(slots)} 条，收到 {len(items)} 条")
                slot = slots[index]
            if slot in variables:
                continue  # 显式 vars 优先，refs 不覆盖
            raw = item if isinstance(item, str) else (
                item.get("url") or item.get("path") or item.get("name") or "")
            variables[slot] = h3_refs.to_comfy(raw, bucket[:-1])
    for key, kind in REF_KEYS.items():
        item = refs.get(key)
        if not item:
            continue
        if key not in entries:
            raise GenError(f"{kind} 槽位不可用：契约里没有 {key}")
        variables.setdefault(key, h3_refs.to_comfy(item, kind))


def _apply_overrides(model: dict, entries: dict, variables: dict) -> None:
    """用户在接入页改过的默认值在这里生效：显式传参 > 覆盖默认值 > 模板原值。"""
    for name, decl in (model.get("params") or {}).items():
        if not isinstance(decl, dict) or not decl.get("default_overridden"):
            continue
        if name in entries and name not in variables:
            variables[name] = decl.get("default")


# ComfyUI 的 KSampler / KSamplerAdvanced 种子是 UINT64（object_info 里 max 为
# 18446744073709551615），但前端是 JS，超过 2^53-1 就没法精确往返。取标准变量
# `seed.max` 的同值。关键是不能套 H3 引擎的 32 位上限：模板里 919066419729659
# 这种大种子会被压成 4294967295，几个不同的种子跑出同一张图，还查不出原因。
COMFY_SEED_MAX = 9007199254740991
# 无契约 / ComfyUI 离线时的保守兜底：ComfyUI 全量节点里 100/366 个 seed 是 INT32，
# 64 位随机值在它们身上必拒单；种子空间损失可以接受，拒单不行。
SEED_FALLBACK_MAX = 2147483647


def _seed_node_max(workflow: str, node_id: str, input_name: str) -> Optional[int]:
    """落点节点在 object_info 里声明的 seed 上限；查不到（离线 / 无节点）返回 None。

    名字里的 `Seed (rgthree)` 这种带括号的节点照样能查 —— object_info 声明的 max
    就是节点自己 VALIDATE_INPUTS 认的那个数（rgthree 是 2^50，不是 UINT64）。
    """
    class_type = ""
    if node_id and workflow:
        class_type = str((_template_node(workflow, node_id) or {}).get("class_type") or "")
    if not (class_type and input_name):
        return None
    try:
        decl = comfy.input_decl(class_type, input_name) or {}
    except Exception:  # noqa: BLE001 - 离线/节点缺失时由调用方兜底
        return None
    mx = decl.get("max")
    if isinstance(mx, (int, float)) and mx >= 1:
        return int(mx)
    return None


def _seed_max_for(entries: Optional[dict], name: str, workflow: str = "") -> int:
    """查 seed 落点节点的真实上限；查不到就保守用 32 位。

    「上限用 64 位」对 KSampler 成立，但不是所有节点都是 64 位：
    LongCatVoiceCloneTTS 等 100 个节点的 seed max=2147483647（INT32），
    随机出 40 亿会直接被 ComfyUI 校验拒单（验收实测：audio/longcat-voice
    随机种子 4070942552 → "Value 4070942552 bigger than max of 214748364"）。
    这里按契约条目的 node/input 反查 object_info 拿真实 max，拿不到
    （ComfyUI 离线 / 无契约）就退 32 位——宁可种子空间小一点，不能必拒单。
    """
    entry = (entries or {}).get(name) or {}
    declared = _seed_node_max(workflow, str(entry.get("node") or ""),
                              str(entry.get("input") or ""))
    return declared if declared else SEED_FALLBACK_MAX


def _template_node(wf_name: str, node_id: str) -> Optional[dict]:
    """读模板里单个节点定义（不走缓存，调用方量小）。"""
    try:
        from .workflows import path_of
        with open(path_of(wf_name), "r", encoding="utf-8") as handle:
            data = json.load(handle) or {}
        return data.get(str(node_id)) if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001
        return None


def _resolve_seeds(variables: dict, node_patch: dict,
                   entries: Optional[dict] = None,
                   workflow: str = "") -> None:
    """种子 -1/0/空 = 随机，落成正随机数（与 H3 引擎同一套约定）。

    不落的话 -1 会原样写进工作流，ComfyUI 的 KSampler 校验 min=0 直接拒单。
    显式正数保持原值；节点补丁里以 seed / noise_seed 结尾的输入同样处理。
    随机上限按落点节点的真实声明走（KSampler 64 位、LongCat 等节点 32 位），
    查不到才退 32 位保守值——按「统一 64 位」随机在 INT32 节点上必拒单。

    ★ 节点补丁这条路以前一律按 2^53-1 随机，没查落点节点 —— 实测
    `Seed (rgthree)` 声明 max=2^50，随机出 7790424715767206 被判
    "Value ... bigger than max of 1125899906842624"，整个任务拒单。
    现在同样先按 `节点号.输入名` 反查 object_info 拿真实上限。
    """
    for name, value in list(variables.items()):
        if name == "seed":
            # 节点声明可能是 UINT64（2^64-1），但校验上限是 2^53-1（JS 安全整数）。
            # 取较小者：INT32 节点仍按声明上限，UINT64 节点收敛到 COMFY_SEED_MAX，
            # 否则默认 seed=-1 随机化后必被 out_of_range 拒单。
            declared = _seed_max_for(entries, name, workflow) if workflow else COMFY_SEED_MAX
            maximum = min(declared, COMFY_SEED_MAX)
            variables[name] = h3_seed.resolve(value, maximum=maximum)
    for key, value in list(node_patch.items()):
        parts = str(key).split(".")
        leaf = parts[-1]
        if leaf not in ("seed", "noise_seed"):
            continue
        declared = _seed_node_max(workflow, parts[0], leaf) if len(parts) > 1 else None
        if h3_seed.fixed(value):
            # 用户写死的种子只受落点节点上限约束，不额外压成 32 位 —— 那是他挑的数。
            maximum = min(declared or COMFY_SEED_MAX, COMFY_SEED_MAX)
        else:
            # 随机：不知道落点上限就按 32 位取，别造一个必被拒单的大数。
            maximum = min(declared or SEED_FALLBACK_MAX, COMFY_SEED_MAX)
        node_patch[key] = h3_seed.resolve(value, maximum=maximum)


def _local_request(model: dict, payload: dict) -> dict:
    """本地通用工作流：公共参数名走 vars，节点号走 params，素材走 refs。

    契约是唯一依据：参数名不在契约里就报错并列出可用项，不做"猜节点号"这种静默错位。
    """
    workflow = str(model.get("workflow") or "")
    entries = _spec_entries(workflow)
    raw_params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
    # 输出路数不是契约变量，不能进 params（会被当成未知参数 400）：单独走 request 字段
    route_mode = str(raw_params.get(PARAM_ROUTE) or "").strip()
    params = {key: value for key, value in raw_params.items() if key != PARAM_ROUTE}
    variables = dict(payload.get("vars")) if isinstance(payload.get("vars"), dict) else {}
    node_patch: dict = {}

    if entries is None:
        # 无契约老模板：把 prompt/seed/steps 这类语义名按工作流里真实存在的节点
        # 与连线翻译成节点补丁。以前直接塞进 params，ComfyUI 找不到这些"节点号"
        # 就静默忽略，任务照样报成功，参数其实一个都没生效。
        try:
            node_patch = gen_semantic.expand(workflow, params,
                                             str(payload.get("prompt") or ""))
        except gen_semantic.SemanticError as exc:
            raise GenError(str(exc)) from exc
    else:
        for key, value in params.items():
            name = str(key)
            if name.isdigit() or "." in name:
                node_patch[name] = value
                continue
            if name not in entries:
                raise GenError(f"{_label(model)} 不支持参数 {name}；可用：{', '.join(sorted(entries))}")
            variables[name] = value
        prompt = str(payload.get("prompt") or "").strip()
        if prompt:
            if "prompt" not in entries:
                raise GenError(f"{_label(model)} 的契约里没有提示词槽，不能用 prompt 传")
            variables.setdefault("prompt", prompt)
        _assign_refs(entries, payload, variables)
        _apply_overrides(model, entries, variables)

    if not variables and not node_patch and entries is None:
        # 没契约的本地工作流才要求显式参数（不然就是盲跑一份未知模板）。
        # 有契约的导入模型允许零参数：应用式一键运行，全部按模板原值。
        raise GenError(
            f"{_label(model)} 需要参数：params（节点补丁）或 vars；"
            "本地通用工作流的窄接口不做节点号猜测"
        )
    # 提示词里的参考图写法按目标模型收口：画布统一写 `<Picture N>`（H3 口径），
    # 但 Qwen-Image-Edit 系只认 `<imageN>`（目录条目用 prompt_ref_style 声明）。
    # 不转的话三个标签会被当成正文编码，三张参考图的指向全部失效——
    # 用户看到的是「明明连了三张图，出来却是三个陌生人」。
    style = str(model.get("prompt_ref_style") or "")
    if style and isinstance(variables.get("prompt"), str) and variables["prompt"]:
        variables["prompt"] = prompt_refs.to_style(variables["prompt"], style)
    _resolve_seeds(variables, node_patch, entries=entries, workflow=workflow)
    return {
        "workflow_json": workflow,
        "params": node_patch,
        "vars": variables,
        "type": str(payload.get("type") or "comfy"),
        "prompt": str(payload.get("prompt") or ""),
        "model_id": str(model.get("id") or ""),
        "provider": str(model.get("provider") or ""),
        "snapshot": payload.get("snapshot") if isinstance(payload.get("snapshot"), dict) else {},
        "client_id": str(payload.get("client_id") or ""),
        "output_route": route_mode if route_mode in ("both", "primary", "early") else "",
    }


def _ui_options(params: dict) -> dict:
    """留一份「用户点选时」的原始选项，不掺后端展开后的契约变量。

    `resolution='1344x768'` 提交时会被展开成 width/height，`output_route` 更是
    从 params 里摘出去走顶层字段；只留 request.params 的话，画布事后只能看到
    一堆像素数字，看不到当时选的比例/档位/是否关闭二采。
    """
    out: dict = {}
    for key, value in (params or {}).items():
        name = str(key)
        if len(out) >= 40:
            break
        if value is None or isinstance(value, (str, int, float, bool)):
            out[name] = value
        elif isinstance(value, dict):
            # 旧格式按节点号补丁：{"115": {"aspect_ratio": "16:9"}}
            for sub, leaf in list(value.items())[:8]:
                if leaf is None or isinstance(leaf, (str, int, float, bool)):
                    out[f"{name}.{sub}"] = leaf
    return out


def _normalize_prompt(payload: dict) -> dict:
    """提示词统一走顶层 prompt（H3 引擎与 _local_request 只认顶层）。

    早期模型应用页把提示词塞在 `params.prompt`：H3 引擎忽略它 → 400「提示词是空的」；
    无契约本地模板把它当节点补丁名 → 静默忽略。做一次兼容归一化，外部脚本与已缓存
    的旧页面不用改也能跑对。
    """
    params = payload.get("params")
    if not isinstance(params, dict):
        return payload
    inner = str(params.get("prompt") or "").strip()
    outer = str(payload.get("prompt") or "").strip()
    out = payload
    if "prompt" in params:
        out = {**out, "params": {k: v for k, v in params.items() if k != "prompt"}}
    if inner and not outer:
        out = {**out, "prompt": inner}
    return out


def submit(payload: Optional[dict] = None) -> dict:
    payload = payload or {}
    if not config.GENERATION_ENABLED:
        raise GenError("生成通道已关闭（SIMPLE_GENERATION_ENABLED=0）")

    # 先留一份「用户点选时」的原始工具选项：往下 resolution 会被展开成 width/height，
    # output_route 会被摘出 params，不留就只剩写回后的像素数字。
    raw_options = _ui_options(payload.get("params"))
    model_id = str(payload.get("model_id") or "").strip()
    if not model_id:
        if not any(payload.get(key) for key in LEGACY_KEYS):
            raise GenError("缺少 model_id（或旧格式的 workflow_json）")
        # 旧契约（画布 inline workflow_json）没有模型目录条目，统一挂到内置根：
        # 这样它同样能享受内置插件配的多 URL 执行池，不会变成漏网的串行任务。
        #
        # `model_id` 必须补一个可识别的值：旧格式把模板名塞在 `type` 里（画布 body
        # 的 type 就是工作流名），任务表因此 model_id 为空 —— 外部 agent 点完生成
        # 拿 generation_status{model_id} 一条都查不到，只能翻全量任务猜哪条是自己的。
        # `template/` 前缀表明它不是目录里的模型（不能被 generation_submit 直接调），
        # 但足以让任务中心与筛选说清「这是哪条模板跑的」。
        from . import app_exec as _app_exec, plugin_roots
        template = str(payload.get("type") or "").strip()
        channel_id = str(payload.get("channel_id") or "").strip()
        # 画布级「只用一台」：整张画布钉在一台机器上时，节点提交不带 channel_id 也会被
        # 前端补上画布的渠道与机器（见 canvas-exec-source.js），这里按同一口径收窄。
        channel_node = str(payload.get("channel_node") or "").strip()
        legacy = {**payload, "ui_options": raw_options,
                  "root_plugin": plugin_roots.DEFAULT_ROOT,
                  "model_id": f"template/{template}" if template else ""}
        # 画布这条旧契约**没有 model_id**，所以以前从来没写过 exec_targets：
        # 应用页选的渠道、全局默认渠道对画布一律不生效，任务只在执行池里被
        # least_queue 随便派一台。这里按渠道补上，口径与窄接口一致：
        # 节点上选了渠道就钉住，没选就跟随全局（多机老配置仍交给池调度）。
        legacy["exec_targets"] = _app_exec.channel_keys(channel_id, channel_node)
        legacy["channel_id"] = channel_id
        legacy["channel_node"] = channel_node
        # 旧契约通道也要补锚点窗：**画布提交走的正是这条路**（body 里没有 model_id，
        # 模板名塞在 type 里）。早先只有窄接口那条分支补，于是画布上点生成等于没补：
        # 接口通、日志干净、出来还是整体晚 0.9167s。workflow 以 workflow_json 为准。
        #
        # 补锚点窗会**把重叠音频传进执行端**（anchor_overlap → comfy.upload_path），
        # 所以必须先绑上节点钉的那台：不绑就走 current_target()（默认本机 8188），
        # 云端渠道上点「口播锚点接续」会变成「往本机传音频」，本机没开 ComfyUI 时
        # 直接 500（2026-11-28 仙云宫实测：h3-lipsync-anchor 500 就是这个）。
        targets = _app_exec.target_of_keys(legacy["exec_targets"])
        try:
            with comfy.target_scope(targets[0] if targets else None):
                legacy = anchor_overlap.compensate(
                    str(payload.get("workflow_json") or ""), legacy)
        except anchor_overlap.AnchorError as exc:
            raise GenError(str(exc)) from exc
        return tasks.submit(legacy)
    payload = _adopt_refs(_normalize_prompt(payload))

    model = gen_catalog.model(model_id)
    if not model:
        raise GenError(f"未知的模型：{model_id}（见 /api/gen/models）")
    if model.get("enabled") is False:
        raise GenError(f"模型 {model.get('label') or model_id} 已停用：去「模型接入」页重新开启后再用")
    provider = _provider_of(model)

    # 统一入口展开虚拟参数 `resolution`：展开后只剩契约里的标准变量名，
    # 模型应用页 / 画布补丁 / 外部脚本三条链路因此不需要各自知道模板形态。
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
    if (gen_resolutions.PARAM in params
            and str(provider.get("id")) in gen_resolutions.LOCAL_PROVIDERS):
        # 云端模型目录里可能自带同名的 resolution 参数（那是云端自己的枚举，
        # 原样透传即可），只有本地模型走本项目的展开逻辑。
        entries = _spec_entries(str(model.get("workflow") or ""))
        try:
            params = gen_resolutions.expand(model, params, entries)
        except gen_resolutions.ResolutionError as exc:
            raise GenError(str(exc)) from exc
        payload = {**payload, "params": params}

    if str(provider.get("id")) == "h3":
        try:
            request = h3_engine.build(model_id, payload)
        except h3_engine.EngineError as exc:
            raise GenError(str(exc)) from exc
    elif model.get("protocol_v2") or (model.get("capabilities") or {}).get("protocol_v2"):
        request = _protocol_request(model, payload)
    elif str(model.get("source_kind") or "") == "external" or \
            (model.get("capabilities") or {}).get("external"):
        request = _external_request(model, payload)
    else:
        # 参考图要**先传进执行端的 input 目录**才能组装进工作流，而选机在提交时
        # 才发生。不先绑一次，上传就落到插件默认地址上：默认地址和执行端不是
        # 同一台时（换过端口 / 加了渠道 / 多 URL 池），文生图照样成功，一带参考图
        # 就报「Invalid image file」——看着像工作流坏了，其实是图传到了另一台机器。
        from . import app_exec as _app_exec
        with comfy.upload_multi_scope(_app_exec.upload_targets(
                model, str(payload.get("channel_id") or ""),
                str(payload.get("channel_node") or ""))):
            request = _local_request(model, payload)
            # 锚点模板（契约里声明 anchor_window 的）：请求时长 +0.9167s，并把上一段
            # 尾音拼到驱动音前面。不做这一步，920 裁掉的 22 帧会把整段内容往前顶
            # 0.9167s —— 就是 11-24 那次「第二段口型全错」的根因。
            try:
                request = anchor_overlap.compensate(str(model.get("workflow") or ""), request)
            except anchor_overlap.AnchorError as exc:
                raise GenError(str(exc)) from exc
    request["ui_options"] = raw_options
    # 静音出片（显式开关）：画布旧格式把字段放顶层，应用页/外部脚本放在 params，
    # 两边都归一到顶层 request，由 workflows.build_workflow 摘输出节点的 audio 输入。
    if isinstance(payload.get("params"), dict) and "mute_audio" in payload["params"]:
        request["mute_audio"] = payload["params"]["mute_audio"]
    # 执行端选择归应用：应用页勾过的 ComfyUI 端点直接决定这次任务能打到哪几台；
    # 没勾过就自动用本机默认端。调试运行页可带 channel_id 临时覆盖本次渠道（不落盘）。
    # root_plugin 只作执行池关闭时的回落目标。
    from . import app_exec, plugin_roots
    request["exec_targets"] = app_exec.resolve_run(
        model, payload.get("channel_id"), str(payload.get("channel_node") or ""))
    request["root_plugin"] = plugin_roots.pid_for(model)

    task = tasks.submit(request)
    return {**task, "model_id": model_id, "provider": provider.get("id")}


def provider_models(provider_id: str) -> list[dict]:
    """给外部脚本/前端下拉用：某个 provider 下的模型。"""
    return gen_catalog.models(provider=str(provider_id or ""))


def status() -> dict[str, Any]:
    return {"generation": bool(config.GENERATION_ENABLED),
            "comfy_url": config.COMFY_URL,
            "providers": len(gen_catalog.providers()),
            "models": len(gen_catalog.models()),
            "tasks": len(getattr(tasks, "TASKS", {}))}
