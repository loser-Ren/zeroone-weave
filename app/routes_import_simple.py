# -*- coding: utf-8 -*-
"""极简导入：选一个类型 + 拖一份工作流，参数按类型自动配好（AGENTS 9.6）。

与专家模式的分工：
  - 专家模式 `POST /api/workflow-exchange/import`：自带 contract，逐参数定制；
  - 极简导入：不收 contract。先用导入器反推一份基线，再用
    `param_studio.standard_panel()` 的对外标准面收窄，最后按用户选的
    kind / subtype 只留关键参数，其余保持工作流原值（fixed）。
  - 要增减参数：导入后去 `/param-panel?source=model|<id>`，那里写回同一份
    `.config.json`，不需要再导一次。

边界：**不改** `workflow_probe.classify()` / `workflow_import.build_contract()` /
`workflow_build.build_config()` 这些共享内核。收窄只作用于本端点生成的契约，
专家模式、老接口、H3 的 libtv 开放面、已有导入数据一律不受影响。
"""
from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException

from . import dependency_check, param_studio, workflow_import

router = APIRouter()

KINDS = ("image", "video", "audio")
SUBTYPES = ("text", "reference")
KIND_CN = {"image": "生成图像", "video": "生成视频", "audio": "生成音频"}
SUB_CN = {"text": "文字生成", "reference": "参考生成"}

# 极简开放面：用户口径「图片 = 分辨率（宽高）+ 提示词」，视频再加时长，
# 参考生成才额外开参考素材槽。变量名沿用 workflows/_spec/standard_vars.json。
PROMPT_VARS = ("prompt",)
SIZE_VARS = ("resolution", "width", "height", "aspect_ratio", "megapixels")
TIME_VARS = ("duration_seconds", "total_frames", "fps")
REF_SINGLES = ("input_image", "first_frame", "last_frame", "mask",
               "source_video", "context_video", "source_audio", "drive_audio")
REF_PREFIXES = ("ref_image_", "ref_video_", "ref_audio_")

# hardcode-ok: 类型→开放面的说明文案，是界面提示而不是模型/模板清单
FACE_LABEL = {
    ("image", ""): "分辨率（宽 / 高）+ 提示词",
    ("video", "text"): "提示词 + 分辨率 + 时长（文字生成，不放参考素材）",
    ("video", "reference"): "提示词 + 分辨率 + 时长 + 参考图 / 视频 / 音频",
    ("audio", ""): "提示词 + 时长 + 参考音频",
}


def simple_face(kind: str, subtype: str) -> tuple:
    """返回 (普通变量白名单, 参考槽前缀白名单)。"""
    if kind == "audio":
        plain = PROMPT_VARS + TIME_VARS
    elif kind == "video":
        plain = PROMPT_VARS + SIZE_VARS + TIME_VARS
    else:
        plain = PROMPT_VARS + SIZE_VARS
    if kind == "audio":
        refs = ("source_audio", "drive_audio", "ref_audio_")
    elif kind == "video" and subtype == "reference":
        refs = REF_SINGLES + REF_PREFIXES
    else:
        refs = ()          # 图片 / 文字生成视频都不开素材槽，要用到参数面板勾
    return plain, refs


def _in_face(var: str, face: tuple) -> bool:
    plain, prefixes = face
    return var in plain or any(var.startswith(p) for p in prefixes)


def _narrow(design: dict, kind: str, subtype: str) -> tuple[dict, int]:
    """把标准面里不属于极简开放面的 open 降为 fixed；不删字段、不改顺序。"""
    face = simple_face(kind, subtype)
    label = FACE_LABEL.get((kind, subtype)) or FACE_LABEL[(kind, "")]
    out = {"fields": {}, "order": list(design.get("order") or []),
           "groups": list(design.get("groups") or [])}
    cut = 0
    for fid, row in (design.get("fields") or {}).items():
        item = dict(row)
        if item.get("mode") == "open" and not _in_face(str(item.get("var") or ""), face):
            item["mode"] = "fixed"
            item["derived"] = False
            item["reason"] = f"极简导入只开放「{label}」；需要它去参数面板手动勾开"
            cut += 1
        out["fields"][fid] = item
    return out, cut


def _document(payload: dict) -> dict:
    """只认 {workflow: doc} / {data: doc}，不允许把元数据拍平混进节点图。"""
    data = payload.get("workflow")
    if data is None:
        data = payload.get("data")
    if isinstance(data, str):
        try:
            return workflow_import.read_bytes(data.encode("utf-8"))
        except workflow_import.ImportFailure as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    if isinstance(data, dict) and data:
        return data
    raise HTTPException(status_code=400, detail="缺少 workflow：先拖一份 ComfyUI 导出的 json")


@router.post("/api/workflow-exchange/import-simple")
def import_simple(payload: dict = Body(default={})):
    """选类型 + 拖文件 → 一次落盘。返回结构与 /import 完全一致，可复用完成卡。"""
    kind = str(payload.get("kind") or "").strip().lower()
    if kind not in KINDS:
        raise HTTPException(status_code=400, detail="先选一个类型：image / video / audio")
    subtype = str(payload.get("subtype") or "").strip().lower()
    if kind == "video" and subtype not in SUBTYPES:
        raise HTTPException(status_code=400, detail="生成视频要说明文字生成还是参考生成：text / reference")
    if kind != "video" and subtype:
        raise HTTPException(status_code=400, detail="只有生成视频需要区分文字生成 / 参考生成")

    doc = _document(payload)
    title = str(payload.get("title") or "").strip()
    name = str(payload.get("name") or "").strip()
    try:
        # UI 格式（nodes/links）先规范化成 API 格式，后续四步口径才一致
        workflow, _ = workflow_import.parse_document(doc)
        slug = workflow_import.slug_of(name or title)
        label = title or name or slug
        meta = {"workflow": f"imported/{slug}.json", "title": label}

        # ① 基线：和正常导入完全同一套反推（不写盘）
        base, _ = workflow_import.build_contract(workflow, slug, label, "")
        # ② 标准面收窄 → 再按用户选的类型收窄到关键参数；dry_run 只编译不写盘
        panel = param_studio.standard_panel(workflow, meta, "", base)
        design, cut = _narrow(panel["design"], kind, subtype)
        cfg = param_studio.save(workflow, meta, design, base, dry_run=True)["contract"]
        fallback = ""
        if not (cfg.get("standard") or cfg.get("custom")):
            cfg = panel["contract"]
            fallback = "这份工作流没有可开放的关键参数，已按标准面保留；到参数面板再调"
        # ③ 一次落盘：契约与目录条目同时就是收窄后的版本
        tag = f"极简导入 · {KIND_CN[kind]}" + (f" · {SUB_CN[subtype]}" if subtype else "")
        desc = (str(payload.get("description") or "").strip() + " | " + tag).strip(" |")[:300]
        out = workflow_import.import_workflow(
            workflow, model_id=str(payload.get("model_id") or ""),
            title=title, name=name, overwrite=bool(payload.get("overwrite")),
            description=desc, contract=cfg,
        )
    except (workflow_import.ImportFailure, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    label_face = FACE_LABEL.get((kind, subtype)) or FACE_LABEL[(kind, "")]
    out["simple"] = {"kind": kind, "subtype": subtype, "face": label_face,
                     "narrowed": cut, "fallback": fallback}
    notes = list(out.get("notes") or [])
    notes.append(f"极简导入按「{label_face}」开放参数，其余保持工作流原值（收窄 {cut} 项）")
    notes.append("要增减参数去参数面板自定义，不用重新导入")
    if fallback:
        notes.append(fallback)
    out["notes"] = notes
    # 依赖清单：只说清要哪些权重/节点、缺什么、放哪、能不能直接下。
    # 老工作流没有 requirements 声明也能从 API json 静态抽出来；UI 格式里
    # 节点的 properties.models 带 ComfyUI 官方的 url/directory，用于一键下载。
    ui = doc if isinstance(doc, dict) and isinstance(doc.get("nodes"), list) else None
    out["dependencies"] = dependency_check.safe_check(workflow, None, ui)
    return out
