# -*- coding: utf-8 -*-
"""随仓库分发的内置模板清单（`workflows/_spec/builtin_apps.json`）。

为什么要这份清单
----------------
模板文件放 `workflows/canvas/` 只是「磁盘上有这个工作流」，用户能不能在画布
模型菜单里看到它、叫什么名字、归到哪一类，是另一件事。以前两件事绑在
`gen_catalog.CATALOG` 里写死，加一个模板要改代码；后来干脆全撤了（换台机器
就 Value not in list）。这里把「清单」变回数据：

  - 模板本体（json + .config.json）放 `workflows/canvas/`，可整目录拷进来；
  - 清单在本文件读的 json 里，一条一个 id，改名字/改分类/摘掉某条都不用动代码；
  - 用户想改就用 `data/gen_catalog.json` 按同 id 覆盖，想下架就在「应用库」里
    软删（进 hidden 清单，文件不动）。

三条约束
--------
1. **只收契约完备的模板**（spec_version 2 且带 `standard` 变量映射）：参数面由
   契约决定，清单里再抄一份就成了两份真相。没契约的老模板不进清单。
2. 工作流文件不存在就**跳过并记一条 diag**：清单里留着、磁盘上没了（手动删了、
   换分支了）不该变成一条点开必 500 的死条目。
3. 这里只给「门面」（名字、短名、分类、说明、默认值覆盖），不给执行参数落点 ——
   落点归契约，执行器按契约的 standard 变量走。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from . import diag

_SPEC_NAME = "builtin_apps.json"
_SCHEMA = "builtin-apps/v1"
# 内置条目的 id 前缀：`_source_of` 侧不再靠前缀判来源（source_kind 显式写），
# 但 id 前缀要能让人一眼看出「这条不是用户导入的」，删的时候走软删。
ID_PREFIX = "builtin/"


def spec_path() -> Path:
    from . import config

    return Path(config.WORKFLOW_DIR) / "_spec" / _SPEC_NAME


def doc() -> dict:
    """清单原文（不做裁剪，给诊断与用例看）。坏文件不抛：目录接口不该因此 500。"""
    import json

    path = spec_path()
    if not path.is_file():
        return {"schema": _SCHEMA, "apps": []}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            raw = json.load(handle) or {}
    except (OSError, json.JSONDecodeError) as exc:
        diag.note("workflow_builtin.read", exc, str(path))
        return {"schema": _SCHEMA, "apps": []}
    return raw if isinstance(raw, dict) else {"schema": _SCHEMA, "apps": []}


def _workdir() -> Path:
    from . import config

    return Path(config.WORKFLOW_DIR)


def _contract_of(workflow: str) -> str:
    """契约路径跟模板同名：`canvas/x.json` → `canvas/x.config.json`（不存在就留空）。"""
    if not workflow.endswith(".json"):
        return ""
    guess = workflow[: -len(".json")] + ".config.json"
    return guess if (_workdir() / guess).is_file() else ""


# 画布递上来的值名 → 契约里的标准变量名。`request_of` 已经覆盖了绝大部分
# （含参考槽），这里只是兜底：目录门面声明的参数必须真的能落地，否则用户改了一个
# 旋钮、提交时被静默丢掉（比「不支持参数」还难发现）。
_CANVAS_VARS = (
    ("prompt", "prompt"),
    ("aspect_ratio", "aspect_ratio"),
    ("megapixels", "megapixels"),
    ("width", "width"),
    ("height", "height"),
    ("batch_size", "batch_size"),
    ("duration", "duration_seconds"),
    ("seed", "seed"),
    ("negative_prompt", "negative_prompt"),
    ("steps", "steps"),
)
_REQUEST_CACHE: dict[str, tuple[tuple[int, int], dict]] = {}


def _request_from_contract(workflow: str) -> dict:
    """按契约反推画布要的 request：参数落点 + 参考槽。

    契约已经把「标准变量 → 节点.输入」写清了，清单里再抄一份就是两份真相
    （改契约忘改清单 → 参数静默写错节点）。所以这里复用**上传模板那条通道**用的
    `workflow_import.request_of()`：同一个契约，内置条目和用户导入的条目生成出
    同形状的 request，画布的 `resource_spec.build_request` 只认这一种。

    只反推 params 是不够的：参考槽（`ref_image_*` / `ref_audio_*`）不带 loader 声明时，
    画布递上来的参考图会被**静默丢掉**——用户挂了三张图，出来的还是纯文生视频。
    """
    from . import workflow_import, workflow_spec, workflows  # 延迟导入：三者都间接依赖本模块

    try:
        cfg = (_workdir() / (_contract_of(workflow) or "")).stat()
        wf = (_workdir() / workflow).stat()
    except OSError:
        return {}
    stamp = (cfg.st_mtime_ns, wf.st_mtime_ns)
    cached = _REQUEST_CACHE.get(workflow)
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        spec = workflow_spec.load(workflow)
        data = workflows.load(workflow)
    except Exception:  # noqa: BLE001 - 契约坏了不该让整个目录 500，_load_spec 会在提交时再报
        return {}
    req = workflow_import.request_of(spec.get("raw") or {}, data)
    params: dict[str, Any] = dict(req.get("params") or {})
    # 单槽模板（语音克隆只有一个 LoadAudio、编辑类模板只有一个 LoadImage）：
    # `request_of` 照样给它配了「加载节点 + 链接」，但槽位名里没有 {i} 下标，
    # 写进去就变成「让 LoadAudio 的 audio 输入去吃一个节点链接」——节点要的是文件名。
    # 这类槽位改成 direct：把上传后的文件名直接写进模板里那个节点的输入。
    refs: dict[str, Any] = {}
    for name, spec_item in (req.get("refs") or {}).items():
        if isinstance(spec_item, dict) and len(spec_item.get("slots") or []) > 1:
            # 多槽、逐条落点（首尾帧 136.first_frame/last_frame、qwen 编辑 425/431/447）：
            # 这一段**不能**进下面的 direct 收口——收口只留第一个槽、max 改成 1，
            # 第 2 张图起全部丢弃（实测首尾帧的第二帧永远失效、编辑模板 ref_image_3 永远接不上）。
            refs[name] = spec_item
        elif isinstance(spec_item, dict) and "{" not in str(spec_item.get("slot") or ""):
            if spec_item.get("drive"):
                # 条件节点上的源音槽（口型模板的 `136.drive_audio`，输入类型是 AUDIO）
                # 要的是**音频链接**，直写文件名等于没接源音：模板把 audio_mode 锁成
                # lock_source，ComfyUI 只回一句 `Audio mode lock_source requires
                # drive_audio`。这类槽必须保留加载节点声明。
                refs[name] = spec_item
            else:
                refs[name] = {"slot": str(spec_item.get("slot") or ""), "max": 1, "direct": True}
        else:
            refs[name] = spec_item
    if refs:
        req["refs"] = refs
        req["clear_refs"] = sorted(refs)
    # 兜底：契约里有、但 request_of 的别名表没认的那几个画布值名
    entries = spec.get("entries") or {}
    for canvas_name, var in _CANVAS_VARS:
        if canvas_name in params:
            continue
        entry = entries.get(var)
        if not isinstance(entry, dict):
            continue
        node, name = str(entry.get("node") or ""), str(entry.get("input") or "")
        if node and name:
            params[canvas_name] = ({"at": f"{node}.{name}", "default": 1}
                                   if canvas_name == "batch_size" else f"{node}.{name}")
    out = {key: value for key, value in req.items() if key != "type"}
    if params:
        out["params"] = params
    if not out.get("refs"):
        out.pop("refs", None)
        out.pop("clear_refs", None)
    _REQUEST_CACHE[workflow] = (stamp, out)
    return out


def _mode_of(kind: str) -> str:
    if "video" in kind:
        return "video"
    if kind == "audio":
        return "audio"
    if kind == "text":
        return "text"
    return "image"


def _inputs_of(ref_slots: dict) -> dict:
    """参考槽上限 → 目录的 inputs 声明。

    画布的「这个工具吃什么素材」只认 `inputs.images/videos/audios.max`（模式推导、
    每工具槽位都从这里来），而清单里写的是更好读的 `capabilities.ref_slots`。
    两处各写一份迟早漂，所以在装配时折算一次：0 的桶不写（不写＝不吃这类素材）。
    """
    table = (
        ("images", "image", "参考图"),
        ("videos", "video", "参考视频"),
        ("audios", "audio", "参考音频"),
    )
    out: dict[str, dict] = {}
    for bucket, accept, label in table:
        limit = int((ref_slots or {}).get(accept) or 0)
        if limit > 0:
            out[bucket] = {"label": label, "max": limit, "accept": accept}
    return out


def _clean(item: Any) -> Optional[dict]:
    """把清单里的一条变成目录认识的模型行；不合格返回 None（并记 diag）。"""
    if not isinstance(item, dict):
        return None
    model_id = str(item.get("id") or "").strip()
    workflow = str(item.get("workflow") or "").strip().replace("\\", "/")
    if not model_id or not workflow:
        diag.note("workflow_builtin.entry", "缺少 id 或 workflow", str(item)[:120])
        return None
    if not model_id.startswith(ID_PREFIX):
        diag.note("workflow_builtin.entry", f"内置条目 id 必须以 {ID_PREFIX} 开头", model_id)
        return None
    if not (_workdir() / workflow).is_file():
        diag.note("workflow_builtin.missing", "模板文件不在了，清单这条先跳过", f"{model_id} → {workflow}")
        return None
    kind = str(item.get("kind") or "video-generic")
    caps = dict(item.get("capabilities") or {})
    row = {
        "id": model_id,
        "provider": str(item.get("provider") or "comfy-local"),
        "kind": kind,
        "label": str(item.get("label") or model_id),
        "short": str(item.get("short") or ""),
        "note": str(item.get("note") or ""),
        "description": str(item.get("description") or ""),
        "workflow": workflow,
        "contract": str(item.get("contract") or _contract_of(workflow)),
        "mode": str(item.get("mode") or _mode_of(kind)),
        # 显式标来源：应用库据此走「软删」，视频选择器据此排在内置位
        "source_kind": "builtin",
        "params": dict(item.get("params") or {}),
        "inputs": dict(item.get("inputs") or _inputs_of(caps.get("ref_slots") or {})),
        "capabilities": caps,
        "pinned": {"rev": str(item.get("rev") or "builtin")},
    }
    for key in ("purpose", "tags", "billing", "cover", "default", "recommended",
                "prompt_ref_style", "tool"):
        if item.get(key) not in (None, "", [], {}):
            row[key] = item[key]
    # 画布的执行落点：按契约自动反推；清单里显式写 request 的只补契约表达不了的那部分
    # （接续源视频这种「写进模板里已有的 LoadVideo」，见 static/js/h3-anchor-source.js）。
    # refs 要按桶合并、不能整块覆盖：接续模板只额外声明 context，把参考图/参考视频
    # 的槽位声明覆盖没了，画布挂了图也会静默丢弃。
    auto = _request_from_contract(workflow)
    explicit = item.get("request") if isinstance(item.get("request"), dict) else {}
    params = {**(auto.get("params") or {}), **(explicit.get("params") or {})}
    refs = {**(auto.get("refs") or {}), **(explicit.get("refs") or {})}
    request: dict = {key: value for key, value in {**auto, **explicit}.items()
                     if key not in ("params", "refs", "clear_refs")}
    if params:
        request["params"] = params
    if refs:
        request["refs"] = refs
        request["clear_refs"] = sorted({*refs, *(auto.get("clear_refs") or []),
                                       *(explicit.get("clear_refs") or [])})
    if request.get("params") or request.get("refs"):
        row["request"] = request
    return row


def apps() -> list[dict]:
    """清单 → 目录行（顺序即清单顺序，选择器里的先后跟着它走）。"""
    rows: list[dict] = []
    seen: set[str] = set()
    for item in doc().get("apps") or []:
        row = _clean(item)
        if not row or row["id"] in seen:
            continue
        seen.add(row["id"])
        rows.append(row)
    return rows


def ids() -> set[str]:
    return {row["id"] for row in apps()}
