# -*- coding: utf-8 -*-
"""ComfyUI UI 格式工作流 → API 格式（可直接提交给 /prompt 的节点图）。

为什么需要这层：编辑器里「保存」得到的是 `nodes` / `links` 图，提交给 ComfyUI 的
必须是 `{节点号: {class_type, inputs}}`。少了这层，用户手上 99% 的工作流都导不进来。

转换只做结构搬家，不改语义：
  * widget 值优先取 `widgets_values_named`（新版导出自带名字，最可靠）；没有就按
    `object_info.input_order` 的顺序对齐 `widgets_values`（老版导出）；
  * 连线取 `links` 表，写成 `[源节点, 输出槽位]`；
  * `Reroute` / `PrimitiveNode` / 旁路(mode=4) 节点穿透，不出现在结果图里；
  * 被禁用(mode=2) 的节点不执行，下游还要用它的值就直接报错，不静默丢连线。

转换结果一定再过一遍 `workflow_probe`，所以这里的推断只影响"参数在哪个位置"，
不影响"工作流跑什么"。
"""
from __future__ import annotations

from typing import Any, Optional

from . import comfy

# object_info 里算「控件」的标量类型；列表类型是 COMBO（下拉）
WIDGET_TYPES = {"INT", "FLOAT", "STRING", "BOOLEAN", "COMBO"}
SKIP_CLASSES = {"Reroute", "PrimitiveNode", "Note", "MarkdownNote", "PreviewAny"}
# KJNodes 的变量收发对：编辑器里当"跨组引用"，提交给 ComfyUI 时必须还原成直连
VAR_CLASSES = {"SetNode", "GetNode"}
# autogrow 素材组的「组名 → 槽名前缀」：编辑器里未接线的槽是 `link: null` 的输入项，
# 它们不产生连线、却正是「这张模板按几个图位设计」的唯一证据，要单独数下来。
AUTOGROW_GROUPS = {"ref_images": "ref_image_", "ref_videos": "ref_video_",
                   "ref_audios": "ref_audio_"}
# 云端导出里混在 widgets_values 中的运行态/前端字段，不是节点输入
_RUNTIME_KEYS = {"videopreview", "upload", "choose audio to upload"}
# 「生成后控制」下拉的取值。它在老版前端里占 widgets_values 的一个位置，
# 新版（frontend 1.16+）不存了 —— 判定必须看值，不能看位置。
CONTROL_AFTER_GENERATE = {"fixed", "increment", "decrement", "randomize"}
MODE_MUTE = 2
MODE_BYPASS = 4
MAX_DEPTH = 32


class UIError(ValueError):
    """UI 格式无法转换（缺控件顺序、连线断裂、节点被禁用等）。路由层统一转 400。"""


def is_ui_format(data: Any) -> bool:
    return isinstance(data, dict) and isinstance(data.get("nodes"), list) and bool(data.get("nodes"))


def _info_of(info: dict, klass: str) -> dict:
    entry = (info or {}).get(klass)
    return entry if isinstance(entry, dict) else {}


def widget_slots(info: dict, klass: str) -> list[tuple[str, bool]]:
    """某节点类的控件顺序：[(输入名, 后面是否跟着 control_after_generate 值)]。

    `seed` 这类输入在编辑器里多带一个「生成后控制」下拉（fixed/randomize），
    它占 `widgets_values` 的一个位置但不进 API。漏掉这一步后面所有控件都会错位。
    """
    entry = _info_of(info, klass)
    if not entry:
        return []
    order = entry.get("input_order") or {}
    spec = entry.get("input") or {}
    names: list[tuple[str, bool]] = []
    for group in ("required", "optional"):
        decls = spec.get(group) or {}
        for name in order.get(group) or list(decls.keys()):
            decl = decls.get(name)
            if not isinstance(decl, list) or not decl:
                continue
            kind = decl[0]
            meta = decl[1] if len(decl) > 1 and isinstance(decl[1], dict) else {}
            if meta.get("forceInput"):
                continue
            if isinstance(kind, list) or str(kind).upper() in WIDGET_TYPES:
                names.append((str(name), bool(meta.get("control_after_generate"))))
    return names


def declared_slots(node: dict) -> list[tuple[str, bool]]:
    """节点自己声明的控件顺序：`inputs[].widget.name`。

    新版 ComfyUI 导出的 UI 图把控件名写回节点上了，有这条就不必查 object_info。
    这条通道是**云端工作流**的关键：厂商的专有节点（当年为 RunningHub 的 `RandomExecutionNode`、
    `EncryptedBgAnchoredColorShift` 之类）在本机 ComfyUI 里根本查不到定义，但它的
    导出自带控件名，一样能正确排出 API 图。
    """
    out: list[tuple[str, bool]] = []
    for item in node.get("inputs") or []:
        if not isinstance(item, dict):
            continue
        widget = item.get("widget")
        name = str(widget.get("name") or "") if isinstance(widget, dict) else ""
        if not name:
            continue
        # 上传控件是前端的：它占 widgets_values 一个位置，但不进 API
        if str(item.get("type") or "").upper() == "IMAGEUPLOAD":
            continue
        # 「生成后控制」同理：占位、不进 API
        if name == "control_after_generate":
            if out:
                out[-1] = (out[-1][0], True)
            continue
        out.append((name, False))
    return out


# 云端下拉框把「枚举值 — 中文说明」整串存进控件值，服务端只认前半段。
# 只认破折号（em/en dash）：`Normal - Describe` 这类英文选项本身带连字符，不能切。
LABEL_SEPS = (" — ", " – ")


def bare_option(value: Any) -> Any:
    """`Ref2VA — 参考生音视频` → `Ref2VA`：只认「单个 ASCII 词 + 破折号 + 说明」形态。"""
    if not isinstance(value, str) or not value:
        return value
    for sep in LABEL_SEPS:
        head, found, _tail = value.partition(sep)
        if found and head and head.isascii() and " " not in head.strip():
            return head.strip()
    return value


def _bare_combos(node: dict, values: dict) -> dict:
    """把 COMBO 控件里的展示标签还原成枚举值；其余控件原样返回。"""
    types = {str(item["widget"].get("name") or ""): str(item.get("type") or "").upper()
             for item in node.get("inputs") or []
             if isinstance(item, dict) and isinstance(item.get("widget"), dict)}
    if not types:
        return values
    return {name: bare_option(value) if types.get(name) == "COMBO" else value
            for name, value in values.items()}


def _widget_values(node: dict, info: dict) -> dict:
    """取节点的控件值：具名字典 > 节点自带控件名 > object_info 顺序。"""
    klass = str(node.get("type") or "")
    slots = declared_slots(node) or widget_slots(info, klass)
    named = node.get("widgets_values_named")
    values = node.get("widgets_values")
    if isinstance(named, dict) and named:
        if slots:
            out = {name: named[name] for name, _ in slots if name in named}
        else:
            out = {str(key): value for key, value in named.items() if key not in _RUNTIME_KEYS}
        return _bare_combos(node, out)
    if isinstance(values, dict):
        # 云端导出常见具名对象：只收声明过的控件，`videopreview` 这类运行态字段不要
        if slots:
            out = {name: values[name] for name, _ in slots if name in values}
        else:
            out = {str(key): value for key, value in values.items() if key not in _RUNTIME_KEYS}
        return _bare_combos(node, out)
    if not isinstance(values, list):
        return {}
    if not slots:
        if values:
            raise UIError(
                f"节点 {node.get('id')}（{klass}）缺少控件名：ComfyUI 离线时无法对齐 "
                "widgets_values，请联网后重试，或用 ComfyUI 的「Save (API Format)」导出"
            )
        return {}
    out = {}
    cursor = 0
    for name, extra in slots:
        if cursor >= len(values):
            break
        out[name] = values[cursor]
        cursor += 1
        if extra:
            # 老版前端在 seed/steps 后面多存一个 control_after_generate（fixed/randomize…），
            # 新版（frontend 1.16+）不再存，而 `input_order` 与节点自带的 widget 名两路
            # 都还声明着它。以前无条件 `cursor += 2`，遇到新导出就把后面的值整体左移一位：
            # KSampler 变成 steps=2.5、cfg="er_sde"、sampler_name="simple"、scheduler=1，
            # 提交上去 ComfyUI 报一串「Value not in list」，用户以为是模型文件不认。
            # 按值判定：下一个确实是那四个取值之一才跳过。
            nxt = values[cursor] if cursor < len(values) else None
            if isinstance(nxt, str) and nxt.strip().lower() in CONTROL_AFTER_GENERATE:
                cursor += 1
    return _bare_combos(node, out)


def _bypass_source(node: dict, link_type: str) -> Optional[int]:
    """旁路节点的上游连线：找类型一致、且已连线的输入。"""
    for item in node.get("inputs") or []:
        if not isinstance(item, dict) or item.get("link") is None:
            continue
        if str(item.get("type") or "") == str(link_type or ""):
            return int(item["link"])
    return None


def _first_link(node: dict) -> Optional[int]:
    for item in node.get("inputs") or []:
        if isinstance(item, dict) and item.get("link") is not None:
            return int(item["link"])
    return None


def var_name(node: dict) -> str:
    """SetNode / GetNode 上的变量名：`widgets_values_named` 优先，其次首个小部件值。"""
    named = node.get("widgets_values_named")
    if isinstance(named, dict):
        for value in named.values():
            if isinstance(value, str) and value.strip():
                return value.strip()
    values = node.get("widgets_values")
    if isinstance(values, list) and values and isinstance(values[0], str):
        return values[0].strip()
    return ""


def _origin(link_id: int, ctx: dict, depth: int = 0) -> tuple[str, Any]:
    """沿连线找真正的来源，返回 ("node", 节点号, 槽位) 或 ("value", 常量)。"""
    if depth > MAX_DEPTH:
        raise UIError("连线穿透层数过深（可能有环），请检查 Reroute / 旁路节点")
    link = (ctx["links"] or {}).get(int(link_id))
    if not link or len(link) < 5:
        raise UIError(f"连线 {link_id} 在 links 表里不存在")
    origin_id, origin_slot = str(link[1]), int(link[2])
    link_type = str(link[5]) if len(link) > 5 else ""
    node = ctx["nodes"].get(origin_id)
    if node is None:
        raise UIError(f"连线 {link_id} 的来源节点 {origin_id} 不存在")
    klass = str(node.get("type") or "")
    mode = int(node.get("mode") or 0)
    if klass == "Reroute":
        upstream = _first_link(node)
        if upstream is None:
            raise UIError(f"Reroute 节点 {origin_id} 没有上游连线")
        return _origin(upstream, ctx, depth + 1)
    if klass == "SetNode":
        # 变量写入端本身不执行：下游直接连它（而不是连 GetNode）时，等价于连它的上游。
        # 云端模板里 `SetNode("*")` 这种无名变量很常见，只按名字查表会漏掉。
        upstream = _first_link(node)
        if upstream is None:
            return "missing", None
        return _origin(upstream, ctx, depth + 1)
    if klass == "GetNode":
        name = var_name(node)
        upstream = (ctx.get("sets") or {}).get(name)
        if upstream is None:
            raise UIError(
                f"变量「{name or origin_id}」只有 GetNode 没有同名 SetNode，"
                "编辑器里的外部变量无法还原成连线"
            )
        return _origin(upstream, ctx, depth + 1)
    if klass == "PrimitiveNode":
        values = node.get("widgets_values") or []
        return "value", (values[0] if values else None)
    if mode == MODE_BYPASS:
        upstream = _bypass_source(node, link_type)
        if upstream is None:
            # 旁路的素材加载节点（LoadImage/LoadAudio 这种链头）在 ComfyUI 里等价于
            # "这条连线不存在"：下游该输入被摘掉即可，不是错误。
            return "missing", None
        return _origin(upstream, ctx, depth + 1)
    if mode == MODE_MUTE:
        raise UIError(
            f"节点 {origin_id}（{klass}）被禁用，但下游仍在引用它；"
            "请在 ComfyUI 里恢复该节点后重新导出"
        )
    return "node", (origin_id, origin_slot)


def _var_table(nodes: dict) -> dict:
    """SetNode 变量名 → 它的上游连线号（GetNode 靠这张表还原成直连）。"""
    table: dict[str, int] = {}
    for node in nodes.values():
        if str(node.get("type") or "") != "SetNode":
            continue
        name = var_name(node)
        upstream = _first_link(node)
        if name and upstream is not None:
            table[name] = upstream
    return table


def _linked_inputs(node: dict, ctx: dict) -> dict:
    """节点上所有连线输入 → API 的 [源节点, 槽位]；常量来源直接写值。"""
    out: dict[str, Any] = {}
    for item in node.get("inputs") or []:
        if not isinstance(item, dict) or item.get("link") is None:
            continue
        widget = item.get("widget") if isinstance(item.get("widget"), dict) else {}
        name = str(widget.get("name") or item.get("name") or "")
        if not name:
            continue
        kind, payload = _origin(int(item["link"]), ctx)
        if kind == "missing":
            ctx["notes"].append(f"{node.get('id')}.{name} 的上游被旁路，连线已移除")
            continue
        if kind == "value":
            out[name] = payload
        else:
            node_id, slot = payload
            out[name] = [str(node_id), int(slot)]
    return out


def declared_autogrow(node: dict) -> dict[str, int]:
    """编辑器里这条节点声明了几个素材槽（含未接线的 `link: null` 项）。

    `_linked_inputs` 只收真连线，会把「加了但没接」的 `ref_images.ref_image_3`
    一起丢掉；可那正是模板作者的设计意图（这张图按 4 个图位摆的）。这里把组名与
    最大序号数出来，交给 `workflow_probe.declared_slot_count` 决定契约开几个槽。
    """
    out: dict[str, int] = {}
    for item in node.get("inputs") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        group, _, tail = name.partition(".")
        prefix = AUTOGROW_GROUPS.get(group)
        if not prefix or not tail.startswith(prefix):
            continue
        index = tail[len(prefix):]
        if index.isdigit():
            out[group] = max(out.get(group, 0), int(index) + 1)
    return out


def _number_ok(value: Any) -> bool:
    if value is None or isinstance(value, bool):
        return True
    if isinstance(value, (int, float)):
        return True
    try:
        float(str(value))
        return True
    except (TypeError, ValueError):
        return False


def _widget_types(node: dict, info: dict, klass: str) -> dict[str, str]:
    """控件名 → 类型（`INT` / `FLOAT` / 枚举列表略过）。节点自带的声明优先。"""
    types: dict[str, str] = {}
    for item in node.get("inputs") or []:
        if not isinstance(item, dict):
            continue
        widget = item.get("widget")
        name = str(widget.get("name") or "") if isinstance(widget, dict) else ""
        if name and name != "control_after_generate":
            types[name] = str(item.get("type") or "").upper()
    spec = _info_of(info, klass).get("input") or {}
    for group in ("required", "optional"):
        for name, decl in (spec.get(group) or {}).items():
            if isinstance(decl, list) and decl and isinstance(decl[0], str):
                types.setdefault(str(name), decl[0].upper())
    return types


def _check_widget_types(node: dict, klass: str, inputs: dict, info: dict) -> None:
    """数值控件拿到非数字 → 抛 UIError，而不是交给 ComfyUI 报一串 value not in list。

    `widgets_values` 是按位置对齐的，错一格就会「cfg 拿到采样器名、scheduler 拿到
    1.0」，ComfyUI 那边只说某个值不在枚举里，用户会以为模型文件不认。类型对不上的
    位置就是错位的位置，这里直接说清楚。
    """
    bad = []
    for name, kind in _widget_types(node, info, klass).items():
        if kind not in ("INT", "FLOAT"):
            continue
        value = inputs.get(name)
        if isinstance(value, (list, tuple)):      # 连线，不是控件值
            continue
        if not _number_ok(value):
            bad.append(f"{name}={value!r}")
    if bad:
        raise UIError(
            f"节点 {node.get('id')}（{klass}）的控件值对不上：{'、'.join(bad[:4])}"
            f"{' 等' if len(bad) > 4 else ''}。这份导出的控件顺序与节点定义不一致，"
            "请用 ComfyUI 的「Save (API Format)」重新导出后再导入")


def check_api_widgets(workflow: dict) -> None:
    """API 格式工作流：采样器控件值类型对不上就抛 UIError。

    API 图不会再过 `to_api`，`_check_widget_types` 那道防线够不着。老版导出把
    `control_after_generate` 混进 widgets_values，转 API 时漏跳一格就整体左移：
    `steps=2.5 / cfg="er_sde" / sampler_name="simple" / scheduler=1`，提交后
    ComfyUI 只回一串 Value not in list。按控件类型认错位，不依赖采样器名单
    （采样器随自定义节点增长，写死名单必过期）；连线与 None 都不是错位。
    """
    bad: list[str] = []
    for node_id, node in (workflow or {}).items():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs") or {}
        if not isinstance(inputs, dict):
            continue
        # 只有同时带这两个控件才是标准采样器族，避免误伤同名输入的其他节点
        if not ("sampler_name" in inputs and "scheduler" in inputs):
            continue
        for name in ("sampler_name", "scheduler"):
            value = inputs.get(name)
            if value is not None and not isinstance(value, (list, str)):
                bad.append(f"节点 {node_id} 的 {name}={value!r} 应为文本")
        for name in ("steps", "cfg", "denoise"):
            value = inputs.get(name)
            if value is not None and not isinstance(value, list) and not _number_ok(value):
                bad.append(f"节点 {node_id} 的 {name}={value!r} 应为数字")
    if bad:
        raise UIError(
            "工作流采样器控件值错位：" + "；".join(bad[:4])
            + (" 等" if len(bad) > 4 else "")
            + "。请用 ComfyUI 的「Save (API Format)」重新导出后再导入")


def to_api(data: dict, info: Optional[dict] = None) -> tuple[dict, list[str]]:
    """UI 格式 → (API 格式节点图, 转换提示)；没做过任何改写时提示为空。"""
    if not is_ui_format(data):
        raise UIError("不是 ComfyUI UI 格式（缺 nodes 数组）")
    info = info if info is not None else _safe_info()
    ctx = {
        "nodes": {str(node.get("id")): node for node in data.get("nodes") or []
                  if isinstance(node, dict) and node.get("id") is not None},
        "links": {int(item[0]): item for item in data.get("links") or []
                  if isinstance(item, (list, tuple)) and item},
        "notes": [],
    }
    ctx["sets"] = _var_table(ctx["nodes"])
    graph: dict[str, dict] = {}
    derived: set[str] = set()      # 靠节点自带控件名转换的类，不要求本机装节点
    unresolved: set[str] = set()   # 有控件值但拿不到控件名：这种才是真缺定义
    for node_id, node in ctx["nodes"].items():
        klass = str(node.get("type") or "")
        mode = int(node.get("mode") or 0)
        if klass in SKIP_CLASSES or klass in VAR_CLASSES or mode in (MODE_MUTE, MODE_BYPASS):
            continue
        inputs = _widget_values(node, info)
        inputs.update(_linked_inputs(node, ctx))
        _check_widget_types(node, klass, inputs, info)
        if declared_slots(node):
            derived.add(klass)
        elif node.get("widgets_values") and klass not in (info or {}):
            unresolved.add(klass)
        meta = {"title": str((node.get("title") or klass))}
        # 未接线的 autogrow 槽在这里没有连线可写进 inputs，但它的「数量」必须留给
        # 契约反推：不然导入后一律按节点类上限（H3 = 9 图）开槽，和模板设计对不上。
        slots = declared_autogrow(node)
        if slots:
            from .workflow_probe import SLOT_DECL_KEY  # 延迟导入：probe 不反向依赖本模块
            meta[SLOT_DECL_KEY] = slots
        graph[node_id] = {
            "class_type": klass,
            "inputs": inputs,
            "_meta": meta,
        }
    if not graph:
        raise UIError("转换后没有可执行节点（可能全是注释/旁路节点）")
    missing = sorted(unresolved)
    if missing:
        raise UIError(
            "本机 ComfyUI 没有这些节点类：" + "、".join(missing)
            + "；请先安装对应自定义节点，或用「Save (API Format)」导出后重试"
        )
    return graph, list(ctx["notes"])


def prune_to(graph: dict, keep: list[str]) -> tuple[dict, list[str]]:
    """只留下能到达 `keep` 里输出节点的子图，返回 (新图, 被剪掉的节点号)。

    云端模板常留一条演示支线（Load3D → SaveImage 之类）：它不参与正片，但
    因为挂着输出节点，平台仍会执行；副本里素材没跟过来就整单失败。剪掉这些
    「与目标产物无关」的分支，任务才只看我们真正要的那条链。
    """
    targets = [str(k) for k in keep if str(k) in graph]
    if not targets:
        return graph, []
    alive: set[str] = set()
    stack = list(targets)
    while stack:
        node_id = stack.pop()
        if node_id in alive or node_id not in graph:
            continue
        alive.add(node_id)
        for value in (graph[node_id].get("inputs") or {}).values():
            if isinstance(value, list) and len(value) == 2 and isinstance(value[0], str):
                stack.append(value[0])
    dropped = sorted(k for k in graph if k not in alive)
    return {k: v for k, v in graph.items() if k in alive}, dropped


def _safe_info() -> dict:
    """ComfyUI 离线时返回空表：此时只能靠 widgets_values_named 转换。"""
    try:
        return comfy.object_info()
    except Exception:  # noqa: BLE001 - 离线不该让导入 500，交给后续判断
        return {}
