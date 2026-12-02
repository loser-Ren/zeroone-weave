# -*- coding: utf-8 -*-
"""外接 API 的 request 模板 → 参数契约反推。

只做一件事：把一个已经能跑的 `external_api` 模型模板，翻译成画布/应用库
能渲染的参数契约草稿。**不发明第二套占位符语法**——认的就是 `_tpl` 那套：

  {{prompt}} / {{negative_prompt}}   标准参数（由 gen_api 补，不进 params）
  {{params.x}}                       自定义参数（示例值驱动类型推断）
  {{refs.images.N}}                  素材槽（URL 直传）
  {{refs.images.N.b64}}              素材槽（base64 inline）
  {{refs.videos.N}} / {{refs.audios.N}}
  {{task_id}}                        轮询期占位符，契约里忽略

反推结果是**草稿**：名字拿得到、类型只能猜。用户在工厂第③步确认后才落盘
（`app_studio.publish`），猜错的地方在设计器里改，不静默生效。
"""
from __future__ import annotations

import re
from typing import Any

PLACEHOLDER = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")
REF_PATH = re.compile(r"^refs\.(images|videos|audios)\.(\d+)(?:\.([a-z0-9_]+))?$")

STANDARD = ("prompt", "negative_prompt")
IGNORED = ("task_id",)
BUCKETS = {"images": ("image", "ref_image"), "videos": ("video", "ref_video"),
           "audios": ("audio", "ref_audio")}
MODE_OF_SUFFIX = {"b64": "base64", "upload_id": "upload", "upload": "upload"}
MAX_PARAMS = 24


class StudioError(ValueError):
    """模板写错 / 超限；消息要能直接给到向导界面上。"""


def placeholders(value: Any) -> list[str]:
    """递归收集模板里的占位符路径，保持出现顺序、去重。"""
    out: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for item in node.values():
                walk(item)
        elif isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, str):
            for match in PLACEHOLDER.findall(node):
                path = match.strip()
                if path and path not in out:
                    out.append(path)

    walk(value)
    return out


def scan(body: Any, examples: dict | None = None) -> dict:
    """扫描模板 → {params, slots, standard, unknown, mode}。

    `examples` 是用户在向导里填的示例值（`{参数名: 值}`），用来推断类型；
    没填就按 text 保守处理——宁可让用户改一次，也不猜错一个枚举。
    """
    examples = examples if isinstance(examples, dict) else {}
    params: dict[str, dict] = {}
    slots: list[dict] = []
    standard: list[str] = []
    unknown: list[str] = []
    for path in placeholders(body):
        if path in IGNORED:
            continue
        if path in STANDARD:
            if path not in standard:
                standard.append(path)
            continue
        ref = REF_PATH.match(path)
        if ref:
            _add_slot(slots, ref)
            continue
        name = _param_name(path)
        if not name:
            unknown.append(path)
            continue
        if len(params) >= MAX_PARAMS and name not in params:
            raise StudioError("模板里的自定义参数超过 %d 个，先收敛一轮再发布" % MAX_PARAMS)
        params[name] = decl(name, examples.get(name))
    return {"params": params, "slots": slots, "standard": standard,
            "unknown": unknown, "count": len(params)}


def _param_name(path: str) -> str:
    """`params.duration` → duration；其余形态（含嵌套）交给 unknown。"""
    if not path.startswith("params."):
        return ""
    name = path[len("params."):].strip()
    if not name or "." in name or name.startswith("_"):
        return ""
    return name[:40]


def _add_slot(slots: list[dict], match: re.Match) -> None:
    bucket, index, suffix = match.group(1), int(match.group(2)), match.group(3)
    kind, prefix = BUCKETS[bucket]
    name = "%s_%d" % (prefix, index + 1)
    if any(row["name"] == name for row in slots):
        return
    slots.append({"name": name, "kind": kind, "bucket": bucket, "index": index,
                  "mode": MODE_OF_SUFFIX.get(str(suffix or ""), "url")})


def infer_type(example: Any) -> tuple[str, list]:
    """示例值 → (控件类型, 选项)。缺示例按 text，不猜 number。"""
    if isinstance(example, bool):
        return "switch", []
    if isinstance(example, (int, float)):
        return "number", []
    if isinstance(example, list):
        options = [item for item in example if isinstance(item, (str, int, float))]
        return ("select", options) if options else ("text", [])
    return "text", []


def decl(name: str, example: Any = None) -> dict:
    """与 `workflow_import.parameter_decls` 同形的参数声明。"""
    typ, options = infer_type(example)
    row: dict[str, Any] = {"label": name, "type": typ}
    if options:
        row["options"] = options
    if typ == "number":
        row["default"] = example
    elif typ == "text" and isinstance(example, str) and example.strip():
        row["default"] = example
    return row


def render(value: Any, ctx: dict) -> Any:
    """预览用的模板渲染：整串恰好一个占位符时保持原类型。

    与 `external_api._tpl` 的保类型改动同口径；混合串（"前缀{{x}}"）仍是字符串。
    """
    if not isinstance(value, str):
        return value
    match = PLACEHOLDER.fullmatch(value.strip())
    if match:
        return lookup(ctx, match.group(1).strip())
    out = value
    for path in placeholders(value):
        found = lookup(ctx, path)
        out = out.replace("{{" + path + "}}", "" if found is None else str(found))
    return out


def lookup(ctx: Any, path: str) -> Any:
    """按 a.b.0 取上下文里的值；取不到返回 None。

    `.b64` 后缀是素材 base64 模式的标记：预览里给示意占位（真实 base64 由
    执行器在提交时编码，见 P1.5 素材传输计划），保证干跑请求体可读。
    """
    path = str(path or "").strip()
    if path.endswith(".b64"):
        base = lookup(ctx, path[:-len(".b64")])
        return "<base64 编码>" if base else None
    cur = ctx
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def render_body(body: Any, ctx: dict) -> Any:
    """整份请求体渲染（预览用）：嵌套 dict / list 逐层走 render。"""
    if isinstance(body, dict):
        return {key: render_body(item, ctx) for key, item in body.items()}
    if isinstance(body, list):
        return [render_body(item, ctx) for item in body]
    return render(body, ctx)
