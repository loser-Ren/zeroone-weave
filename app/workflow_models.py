# -*- coding: utf-8 -*-
"""模型文件名占位符 → 本机实际文件名。

为什么要有这一层：
  仓库里的工作流是公开的，不能带个人模型命名（可能是私有微调、也可能触发托管平台的内容政策）。
  所以工作流文件里只写占位符，真实文件名放在 `.env`（不入库），加载时透明替换。

替换时机：
  `workflows.load()` 读工作流、`workflows._load_spec()` 读契约，两处都过一遍，
  保证 `locked` 校验比较的是替换后的同一份值。

没配置时占位符原样保留：浏览画布、排节点、存盘都正常，只有真正提交生成任务时
ComfyUI 会报「模型不存在」——这是有意为之，避免公开仓库分发私有模型线索。
"""
from __future__ import annotations

import copy
import difflib
import json
import re
from pathlib import Path
from typing import Any, Optional

from . import config

# 占位符 -> 配置名（实际环境变量是 SIMPLE_<name>）。只列常用三项，其余用 SIMPLE_MODEL_MAP。
PLACEHOLDERS: dict[str, str] = {
    "h3-base-model.safetensors": "MODEL_H3_UNET",
    "h3-single-unit-model.safetensors": "MODEL_H3_UNET_SINGLE",
    "h3-text-encoder.safetensors": "MODEL_H3_TEXT_ENCODER",
}
# placeholderize_workflows.py 生成的安全占位符也统一叫 model-*。后续新增模型时沿用这个
# 约定，就能被「提交前占位符必须映射」检查发现；否则漏配会一路到 ComfyUI 才报错。
GENERATED_PLACEHOLDER_RX = re.compile(
    r"^model-[A-Za-z0-9-]+\.(?:safetensors|ckpt|pt|pth|bin|gguf|onnx)$", re.I)


def is_placeholder(value: Any) -> bool:
    value = str(value or "")
    return value in PLACEHOLDERS or bool(GENERATED_PLACEHOLDER_RX.fullmatch(value))


def _clean(value: Any) -> str:
    return str(value or "").strip()


_DEFAULT_CACHE: dict[str, Any] = {"path": "", "mtime": -1.0, "data": None}


def _default_file() -> "object":
    return Path(config.WORKFLOW_DIR) / "_spec" / "model_map.default.json"


def defaults() -> dict[str, dict]:
    """随包默认映射（`_spec/model_map.default.json`）：{占位符: {file, role, title}}。

    为什么要有这份：安装版里 `.env` 不带（那是「这台机器」的配置，不能随包发），
    于是每个占位符都没人解——用户第一次点生成就撞「占位符没有映射到真实文件名」，
    还找不到该改哪个文件。这份表把**公开权重**的默认名字写进包里，装完能直接跑；
    本机命名不同的人再用 `.env` 的 `SIMPLE_MODEL_MAP` 覆盖（`.env` 优先级更高）。

    只读不写、坏文件当没有：它是模板数据的一部分，不该让服务起不来。
    按 mtime 缓存——冻结版升级会覆写它，缓存要能跟着变。
    """
    path = _default_file()
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    cache = _DEFAULT_CACHE
    if cache["path"] == str(path) and cache["mtime"] == mtime and cache["data"] is not None:
        return cache["data"]
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    entries = raw.get("entries") if isinstance(raw, dict) else None
    table: dict[str, dict] = {}
    if isinstance(entries, dict):
        for placeholder, item in entries.items():
            if not isinstance(item, dict):
                continue
            file = _clean(item.get("file"))
            if not file:
                continue
            table[str(placeholder)] = {
                "file": file,
                "role": _clean(item.get("role")),
                "title": _clean(item.get("title")),
            }
    cache.update({"path": str(path), "mtime": mtime, "data": table})
    return table


def mapping() -> dict[str, str]:
    """当前生效的占位符映射。

    优先级从低到高：随包默认表 → `SIMPLE_MODEL_*` 单项 → `SIMPLE_MODEL_MAP`。
    后者是「这台机器」的真实命名，必须能盖掉默认值——否则同一个占位符在
    两处指向不同文件时，用户改了 `.env` 却不生效。
    """
    table: dict[str, str] = {placeholder: item["file"]
                             for placeholder, item in defaults().items() if item.get("file")}
    for placeholder, key in PLACEHOLDERS.items():
        real = _clean(config.env(key))
        if real:
            table[placeholder] = real
    raw = _clean(config.env("MODEL_MAP"))
    if raw:
        try:
            extra = json.loads(raw)
        except json.JSONDecodeError:
            extra = None
        if isinstance(extra, dict):
            for placeholder, real in extra.items():
                real = _clean(real)
                if real:
                    table[str(placeholder)] = real
    return table


def title_of(placeholder: str) -> str:
    """占位符的人话名（默认表里有 title 就用它，报错时比文件名好懂）。"""
    item = defaults().get(placeholder) or {}
    return _clean(item.get("title")) or placeholder


def endpoint_mapping(endpoint_id: str) -> dict[str, str]:
    """端点专属改名表（data/model_maps.json）。没配过的端点返回空表。

    为什么单独一份：`.env` 里那张表描述的是「本机这批文件叫什么」，接到云端
    ComfyUI 时那台机器是另一套预制模型。一份表只能伺候一台机器，换端点就得改
    `.env` 重启 —— 端点表让两台机器各存各的名字。

    本机端点不吃通配项（`model_maps.WILDCARD`）：通配写的是「同一个镜像 clone 出来
    的云机」，套到本机会把 Windows 的 `A\\x` 改成 `A/x`。判定按地址认，不按「是不是
    ch-local」——用户完全可以自己登记一条指向 127.0.0.1 的渠道。
    """
    if not endpoint_id:
        return {}
    from . import channels, model_maps  # 延迟导入：只读 .env 的路径不该被数据层拖慢

    target = comfy_target()
    local = (str((target or {}).get("endpoint_id") or "") == str(endpoint_id)
             and channels.is_local_url(str((target or {}).get("base") or "")))
    return model_maps.table(endpoint_id, local=local)


def comfy_target() -> dict:
    """任务线程当前绑定的执行端（没绑定返回空字典）。"""
    from . import comfy  # 延迟导入，理由同 unknown_models

    return comfy.current_target() or {}


def current_endpoint_id() -> str:
    """任务线程当前选中的执行端点；没选中（走的全局闸门）返回空串。"""
    from . import comfy  # 延迟导入，理由同 unknown_models

    return str((comfy.current_target() or {}).get("endpoint_id") or "")


def relocalize(value: Any, endpoint_id: str = "",
               table: dict[str, str] | None = None) -> Any:
    """把「已按全局表换成本机名」的工作流，再换到某个端点认的名字。

    `workflows.load()` 已经用全局表把占位符换成了本机真实文件名，所以这里要反过来：
    本机名 → 占位符 → 端点表。端点表里直接写了本机名的（跨机器改名）先命中——
    工作流里本来就有两种写法，占位符和裸文件名混着用。
    """
    extra = endpoint_mapping(endpoint_id)
    if not extra:
        return value
    table = mapping() if table is None else table
    back = {real: placeholder for placeholder, real in table.items()}
    cache: dict[str, str] = {}

    def one(text: str) -> str:
        hit = cache.get(text)
        if hit is not None:
            return hit
        out = text
        if text in extra:
            out = extra[text]
        else:
            placeholder = back.get(text)
            if placeholder and placeholder in extra:
                out = extra[placeholder]
        cache[text] = out
        return out

    def walk(node: Any) -> Any:
        if isinstance(node, str):
            return one(node)
        if isinstance(node, list):
            return [walk(item) for item in node]
        if isinstance(node, dict):
            return {key: walk(item) for key, item in node.items()}
        return node

    return walk(value)


def _leaf(text: str) -> str:
    """模型名的末段（不分大小写）：`Moss\\x.safetensors` 与 `Moss/x` 都取 `x`。"""
    return str(text or "").replace("\\", "/").split("/")[-1].lower()


def _parent(text: str) -> list[str]:
    """模型名的目录段（不分大小写、不分分隔符）：`A\\B\\x` → ['a', 'b']。"""
    parts = str(text or "").replace("\\", "/").split("/")
    return [part.lower() for part in parts[:-1] if part]


def pick(text: str, cands: list[str]) -> str:
    """在一组候选里按「末段名」挑出唯一的那一个；挑不出返回空串（调用方保持原样）。

    1. 末段唯一命中 → 就是它：分隔符不同（`\\` / `/`）、子目录层数不同一次修掉，
       不需要知道对面是什么系统。
    2. 末段重名 → 再比目录段（不分大小写与分隔符，候选的目录以工作流写的目录
       结尾才算）：`FLUX2-IDEOGRAM4/flux2-vae` 对上 `FLUX2-IDEOGRAM4\\flux2-vae`，
       不会对上 `Flux\\flux2-vae`。目录也分不出唯一就不猜 —— 猜错目录比保持原样
       更糟（原样至少会报错，猜错会静默跑另一个模型）。
    """
    same = [item for item in cands if _leaf(item) == _leaf(text)]
    if len(same) == 1:
        return same[0]
    if len(same) < 2:
        return ""
    parent = _parent(text)
    hits = [item for item in same
            if parent and _parent(item)[-len(parent):] == parent]
    return hits[0] if len(hits) == 1 else ""


def _node_inputs(node: Any) -> tuple[str, dict]:
    """是 ComfyUI API 格式的节点（`class_type` + `inputs`）就返回两者，否则 ("", {})。"""
    if not isinstance(node, dict):
        return "", {}
    cls, inputs = node.get("class_type"), node.get("inputs")
    if isinstance(cls, str) and cls.strip() and isinstance(inputs, dict):
        return cls.strip(), inputs
    return "", {}


def _accepts(info: Optional[dict], class_type: str, input_name: str) -> list[str]:
    """这个节点的这个输入**自己的**候选清单；拿不到返回空。

    空的含义是「说不准」：节点表里没这个节点、这个输入不是枚举、或者节点表还没
    读进来 —— 这时调用方退回全节点并集的老口径，不拿空清单去判人家配错。
    只有清单里确实有模型文件（任一项带模型扩展名）才算文件型枚举。
    """
    from . import comfy  # 延迟导入，理由同 unknown_models

    try:
        options = comfy.options_in(info, class_type, input_name)
    except Exception:  # noqa: BLE001 - 节点表形状不对就当说不准
        return []
    names = [item for item in options if isinstance(item, str)]
    if not any(item.lower().endswith(comfy.MODEL_EXTS) for item in names):
        return []
    return names


def _remap(node: Any, fn, info: Optional[dict], tag: str = "",
           accepts: Optional[list] = None) -> Any:
    """按结构遍历工作流，字符串交给 `fn(text, accepts, tag)` 换成新值，其余原样重建。

    走到「节点」这一层（`class_type` + `inputs`）时，每个输入按节点表算出自己的
    候选清单与标签 `节点.输入`；节点之外的字符串（_meta 等）沿用上层的清单（通常是空）。
    """
    if isinstance(node, str):
        return fn(node, accepts or [], tag)
    if isinstance(node, list):
        return [_remap(item, fn, info, tag, accepts) for item in node]
    if not isinstance(node, dict):
        return node
    cls, inputs = _node_inputs(node)
    out: dict = {}
    for key, item in node.items():
        if cls and key == "inputs":
            out[key] = {name: _remap(val, fn, info, "%s.%s" % (cls, name),
                                     _accepts(info, cls, name))
                        for name, val in inputs.items()}
        else:
            out[key] = _remap(item, fn, info, tag, accepts)
    return out


def normalize_to_pool(value: Any, pool: set[str] | None = None,
                      table: dict[str, str] | None = None,
                      info: Optional[dict] = None) -> tuple[Any, list[dict]]:
    """把模型路径改写成**当前执行端**认的那一种写法，返回 (新结构, 改写记录)。

    为什么需要：工作流的模型名带子目录时是本机写法 `Moss\\KOOK-...safetensors`，
    而跑在 Linux 上的 ComfyUI（云端镜像）只认 `Moss/KOOK-...` —— 反斜杠在 Linux
    里不是分隔符，是一个普通字符，于是整串比对失败，用户看到的是「文件名 ComfyUI
    不认」。反过来也成立：本机 pool 给的是 `\\` 时，提交 `/` 写法一样过不去。

    为什么用「按清单反查」而不是「判断远端就换分隔符」：清单里混着两种偏差 ——
    分隔符不同，子目录层数也不同（`Qwen\\qwen3vl_32b...` 在云端是裸的
    `qwen3vl_32b...`，因为文件就放在 text_encoders 根）。按末段名去找唯一命中，
    一次把两种偏差都修掉，而且不需要知道对面是什么系统。

    按**该节点该输入**的候选清单核对（2026-11-28 起）：全节点表的文件名并集里混着
    别的节点的写法 —— 同一个文件，原生 CLIPLoader 按 `\\` 列、某个自定义节点按
    `/` 列，并集里「认」不等于这个节点认（实证：改名表把本机名改成了 `/` 写法，
    并集放行，ComfyUI 原生节点拒单）。节点表拿不到（`info` 为空）时退回并集。

    只在**能唯一确定**时改写：`pick` 挑不出候选就保持原样，拿不到 pool 也原样返回，
    和 ensure_known 的「查不了不等于配错」保持一致。
    """
    from . import comfy  # 延迟导入，理由同 unknown_models
    if pool is None:
        # 这一步只是「锦上添花」的对齐：读不到清单就原样交下去，交给 ensure_known
        # 按它自己的口径判。不捕 Exception 的话，一次 object_info 异常就会让整个
        # 生成任务在提交前挂掉——本可以照常跑的工作流也不跑了。
        try:
            pool = comfy.file_options()
        except Exception as exc:  # noqa: BLE001
            from . import diag
            diag.note("normalize_to_pool", exc)
            return value, []
        # 同一份表：file_options 刚把节点表读进内存，这里只读缓存、不再走网络
        info = comfy.cached_info()
    if table is None:
        table = mapping()
    if not pool:
        return value, []
    exts = comfy.MODEL_EXTS
    by_leaf: dict[str, list[str]] = {}
    for item in pool:
        by_leaf.setdefault(_leaf(item), []).append(item)
    back = reverse(table)
    changes: list[dict] = []

    def one(text: str, accepts: list[str], _tag: str) -> str:
        if not text.lower().endswith(exts):
            return text
        cands = accepts or by_leaf.get(_leaf(text)) or []
        if text in cands:
            return text
        fixed = pick(text, cands)
        if not fixed:
            return text  # 这个输入的清单里没有可对应的：不回落并集，交给 ensure_known 点名
        changes.append({"from": text, "to": fixed, "placeholder": back.get(text, "")})
        return fixed

    return _remap(value, one, info), changes


def apply_repairs(value: Any, repairs: list[dict]) -> tuple[Any, list[dict]]:
    """按 ComfyUI **当场**列的候选清单，把被拒的输入改成它认的那一个。

    和 `normalize_to_pool` 的分工：那边是**猜**（拿我们缓存的节点表反查，缓存可能
    来自别的机器），这边是**被告知**（对面把「我这儿有哪些」直接写在报错里）。
    所以这条只在提交失败后跑一次，改完重提即止，不连环猜。

    三条不动的规矩：
    - 只改「同一个节点、同一个输入、值还是原样」的条目。中间被别的流程改过就跳过，
      以别处为准。
    - 只按末段名 + 目录段挑**唯一**候选（`pick`）。挑不出就保持原样 —— 猜错等于
      静默跑另一个模型，比让任务带着原始报错失败糟得多。
    - 返回新结构，调用方手里的原图不被就地改（快照/重试都还要用）。
    """
    if not repairs or not isinstance(value, dict):
        return value, []
    out = copy.deepcopy(value)
    changes: list[dict] = []
    for row in repairs:
        node = out.get(str((row or {}).get("node") or ""))
        inputs = node.get("inputs") if isinstance(node, dict) else None
        name = str((row or {}).get("input") or "")
        if not isinstance(inputs, dict) or name not in inputs:
            continue
        current = inputs.get(name)
        if not isinstance(current, str) or current != row.get("value"):
            continue
        options = [str(item) for item in (row.get("options") or []) if isinstance(item, str)]
        fixed = pick(current, options)
        if not fixed or fixed == current:
            continue
        inputs[name] = fixed
        changes.append({"from": current, "to": fixed, "placeholder": "",
                        "node": str(row.get("node") or "")})
    return out, changes


def unresolved(value: Any, table: dict[str, str] | None = None) -> list[str]:
    """返回仍未被映射的占位符（用于提交前给出明确错误，而不是等 ComfyUI 报 Value not in list）。"""
    table = mapping() if table is None else table
    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, str):
            if is_placeholder(node) and node not in table:
                found.add(node)
        elif isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            for item in node.values():
                walk(item)

    walk(value)
    return sorted(found)


def hint(placeholders: list[str]) -> str:
    """把占位符列表变成「该配哪些环境变量」的一句话。"""
    keys = ["SIMPLE_" + PLACEHOLDERS.get(item, "MODEL_MAP") for item in placeholders]
    return "、".join(dict.fromkeys(keys))


class MissingModelMapping(RuntimeError):
    """占位符没配映射就提交了：与其让 ComfyUI 回一句 Value not in list，不如提前说清楚。"""


def ensure_resolved(value: Any) -> None:
    """占位符在默认表 + 本机表里都查不到时，报一条能照着做的错。

    报错要回答三个问题，少一个用户就得猜：缺的是什么（人话名）、该把配置写进
    哪个文件（安装版里仓库根的 `.env` 根本不存在）、照抄什么格式。所以附一段
    可以直接粘进 `.env` 的 JSON 片段，键就是缺的那几个占位符。
    """
    pending = unresolved(value)
    if not pending:
        return
    lines = []
    for item in pending:
        title = title_of(item)
        lines.append(item if title == item else "%s（%s）" % (item, title))
    snippet = json.dumps({item: "<ComfyUI 里的真实文件名>" for item in pending},
                         ensure_ascii=False)
    raise MissingModelMapping(
        "工作流里的模型占位符没有映射到真实文件名：" + "、".join(lines)
        + "。随包默认表（workflows/_spec/model_map.default.json）里没有这几个，"
        + "说明它们不是默认模板用的那一批。把下面这段写进 "
        + str(config.env_file())
        + " 的 SIMPLE_MODEL_MAP= 后面（一行，等号后直接跟 JSON），保存后重启服务：\n"
        + snippet
        + "\n也可以跑 python scripts/check_model_map.py 看这台机器上到底有哪些文件。"
    )


class ModelFileMissing(RuntimeError):
    """映射过去的文件名 ComfyUI 不认：占位符检查全绿，但跑起来必报 Value not in list。"""


class NodeMissing(RuntimeError):
    """工作流声明的节点当前执行端没装：模型名全绿，提交过去照样跑不通。"""


def reverse(table: dict[str, str] | None = None) -> dict[str, str]:
    """真实文件名 → 占位符。报错时要说清「是 .env 里哪一条配错了」。"""
    table = mapping() if table is None else table
    return {real: placeholder for placeholder, real in table.items()}


# 只改精度、不改权重的修饰词：同一个模型的另一种量化。
# int8/fp8 是「同一个文件压得更小」，改映射指过去是对的；turbo/lightning 等蒸馏词
# 不在这个表里 —— 它们是另一套权重（步数与 CFG 都不同），下面的 _weights_key 会
# 让两者区分开。
_QUANT_TOKENS = frozenset({
    "int4", "int8", "fp4", "fp8", "fp16", "bf16", "fp32", "nvfp4", "awq", "gptq",
    "convrot", "scaled", "e4m3fn", "e5m2", "q4", "q8",
})


def _weights_key(value: str) -> str:
    """去掉精度/量化修饰后的名字：用来分「另一种量化」和「另一套权重」。

    `qwen_image_2.1_bf16` 与 `qwen_image_2.1_int8_convrot` 都归到 `qwen_image_2_1`
    —— 同一个权重，只是精度不同，改名表指过去是对的。
    `qwen_image_2.1_turbo_int8_convrot` 归到 `qwen_image_2_1_turbo` —— 蒸馏版，
    步数、CFG、采样器都为它单独调过，指过去等于拿原权重的参数跑它。
    """
    stem = _leaf(value).rsplit(".", 1)[0]
    parts = re.split(r"[_\-. ]+", stem)
    return "_".join(part for part in parts if part and part not in _QUANT_TOKENS)


def _family(value: str) -> str:
    """文件名家族：krea2_turbo_int8 → krea2，qwen3vl_4b_fp8 → qwen3vl。

    只用来收窄「最接近的是」的候选：云端只有 H3 时，全池子做相似度会把
    `krea2_turbo` 指到 `minimax_h3_ref2va` 上 —— 那是假线索，比不说更糟。
    """
    leaf = str(value or "").replace("\\", "/").split("/")[-1].lower()
    stem = leaf.rsplit(".", 1)[0]
    return stem.split("_")[0].split("-")[0]


def _near(text: str, cands) -> str:
    """`text` 最接近的候选名：先比末段（不分大小写与分隔符），没有再在同族里找相似的。

    末段对上可能有多个（两个目录下同名文件）—— 用「 / 」连起来一起说，
    让用户自己挑目录，比随便挑第一个强。
    """
    leaf = _leaf(text)
    near = [item for item in cands if _leaf(item) == leaf]
    if not near:
        fam = _family(text)
        kin = [item for item in cands if _family(item) == fam]
        ext = text.lower().rsplit(".", 1)[-1]
        same = [item for item in kin if item.lower().rsplit(".", 1)[-1] == ext]
        near = difflib.get_close_matches(text, same or kin, n=1, cutoff=0.6)
    return " / ".join(near[:3])


def unknown_models(value: Any, pool: set[str] | None = None,
                   table: dict[str, str] | None = None,
                   info: Optional[dict] = None) -> list[dict]:
    """workflow 里「看着是模型文件、但 ComfyUI 不认」的值，带最近的候选名。

    pool 为空表示没拿到 ComfyUI 清单：这时候返回空列表 —— 查不了不等于配错了，
    不能因为一次 object_info 超时就让所有生成失败。

    有节点表（`info`）时按**该节点该输入**的候选清单判（口径同 normalize_to_pool），
    报错项多带一个 `node`（`CLIPLoader.clip_name`），提示直接指向那个输入的候选；
    节点表里说不准的输入退回全节点并集。同一个值可能在一个节点里认、在另一个
    节点里不认，所以按 (值, 占位符, 提示) 去重，不按值去重。
    """
    if not pool:
        return []
    from . import comfy  # 延迟导入：comfy 会加载 httpx 与渠道插件，别拖慢纯读取路径

    exts = comfy.MODEL_EXTS
    back = reverse(table)
    found: list[dict] = []
    seen: set[tuple] = set()

    def collect(text: str, accepts: list[str], tag: str) -> str:
        if not text.lower().endswith(exts):
            return text
        cands = accepts or pool
        if text in cands:
            return text
        hint = _near(text, cands)
        key = (text, back.get(text, ""), hint)
        if key not in seen:
            seen.add(key)
            found.append({"value": text, "placeholder": back.get(text, ""),
                          "hint": hint, "node": tag})
        return text

    _remap(value, collect, info)
    return found


def ensure_known(value: Any, endpoint_id: str = "",
                 table: dict[str, str] | None = None) -> None:
    """提交前把「映射写错」拦在这里，别让用户去读 ComfyUI 的 Value not in list。

    `endpoint_id` 非空表示这次提交走的是某个具体执行端：报错要把端点说出来，
    并区分「名字配错」和「这台机器压根没装」——后者改 `.env` 永远修不好。
    """
    if not config.MODEL_GUARD:
        return
    from . import comfy  # 延迟导入，理由同 unknown_models

    try:
        pool = comfy.file_options()
    except comfy.ComfyError:
        return  # 读不到清单就跳过校验：不能因为查不了就不让生成
    if not pool:
        return
    # 同一份表：file_options 刚读进内存的节点表，按节点按输入核对时用（不走网络）
    info = comfy.cached_info()
    table = mapping() if table is None else table
    bad = unknown_models(value, pool, table, info)
    if not bad:
        return
    lines = []
    for item in bad:
        line = item["value"]
        if item["placeholder"]:
            line = "%s（.env 里 %s）" % (line, item["placeholder"])
        if item["hint"]:
            line += "，最接近的是 %s" % item["hint"]
        lines.append("%s：%s" % (item["node"], line) if item.get("node") else line)
    # 「最接近的候选」未必是同一条权重的另一种量化：云端常只装 turbo/lightning
    # 蒸馏版，名字像、权重不是一套。那种情况下改映射等于拿原权重的步数与 CFG 去跑
    # 蒸馏权重（2026-11-28 ep-f466eb90c0 实证：只有 qwen_image_2.1_turbo_int8），
    # 所以话术要分开——不然用户会照着「配同义名」把配置改成一个看着能跑、画质变味的状态。
    other = [item for item in bad
             if item["hint"]
             and _weights_key(item["hint"].split(" / ")[0]) != _weights_key(item["value"])]
    tail = ("改 %s 的 SIMPLE_MODEL_MAP 后重启服务；"
            "也可以跑 python scripts/check_model_map.py 一次看全部对不上的条目。"
            % config.env_file())
    base = str((comfy.current_target() or {}).get("base") or "")
    if endpoint_id:
        if other:
            tail = ("这台执行端（%s）装的是同族的另一套权重（见上），和这里要的不是同一个文件——"
                    "model_maps.json 只能改名字，改不了这份工作流为原权重调好的步数与 CFG，"
                    "指过去等于用不对的参数跑另一套权重。换一条为它配套的工作流/工具，"
                    "或把这个权重传到这台机器的数据盘。"
                    "体检：python scripts/check_model_map.py --endpoint %s"
                    % (base or endpoint_id, endpoint_id))
        else:
            # 有端点表却还漏，说明这条没配；没配端点表就当整台机器都没装这些模型
            tail = ("这台执行端（%s）的候选清单只有 %d 个模型文件。"
                    "如果它本来就装着别的版本，在 data/model_maps.json 里给端点 %s 配同义名；"
                    "如果是云端官方镜像，它可能根本没装这些模型——改名字不会让文件长出来，"
                    "换回装了模型的那台，或者把模型传到云端数据盘。"
                    "体检：python scripts/check_model_map.py --endpoint %s"
                    % (base or endpoint_id, len(pool), endpoint_id, endpoint_id))
    head = ("工作流里的模型文件在这台执行端没有对应版本（不是改名、也不是编码问题）："
            if other else
            "工作流里的模型文件名 ComfyUI 不认（改了名、漏了子目录、或复制时编码坏了）：")
    raise ModelFileMissing(head + "；".join(lines) + "。" + tail)


def ensure_nodes(value: Any, endpoint_id: str = "") -> None:
    """提交前按当前执行端的节点表核对工作流用到的 class_type。

    和 ensure_known 一样是「查得到才拦」：object_info 拿不到就跳过，不能因为
    一次网络超时就判节点缺失。区别是它按 class_type 核对，模型改名不影响结果。
    """
    if not config.NODE_GUARD:
        return
    from . import comfy  # 延迟导入，理由同 unknown_models

    try:
        info = comfy.object_info()
    except comfy.ComfyError:
        return
    if not info:
        return

    wanted: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            name = node.get("class_type")
            if isinstance(name, str) and name.strip():
                wanted.add(name.strip())
            for item in node.values():
                walk(item)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(value)
    missing = sorted(wanted - set(info))
    if not missing:
        return
    base = str((comfy.current_target() or {}).get("base") or "")
    if endpoint_id:
        where = "执行端 %s（%s）" % (endpoint_id, base or "地址未知")
        remedy = ("这台执行端的节点表只有 %d 个节点。装齐节点包后重启 ComfyUI；"
                  "如果是云端官方镜像，它可能根本没装这些自定义节点——"
                  "换回装了的机器，或把节点包装到云端。"
                  "可用 /object_info 看它认得哪些节点。" % len(info))
    else:
        where = "本机 ComfyUI"
        remedy = ("本机 /object_info 里没有这些节点，装齐对应节点包后重启 ComfyUI，"
                  "或换一条不依赖它们的工作流。核对入口：python run.py --check")
    raise NodeMissing(
        "工作流用到的节点在%s没装：%s。%s"
        % (where, "、".join(missing[:8]) + (" 等 %d 个" % len(missing) if len(missing) > 8 else ""),
           remedy)
    )


def localize(value: Any, table: dict[str, str] | None = None) -> Any:
    """递归把字符串值里的占位符换成真实文件名；未配置时原样返回。"""
    table = mapping() if table is None else table
    if not table:
        return value
    if isinstance(value, str):
        return table.get(value, value)
    if isinstance(value, list):
        return [localize(item, table) for item in value]
    if isinstance(value, dict):
        return {key: localize(item, table) for key, item in value.items()}
    return value
