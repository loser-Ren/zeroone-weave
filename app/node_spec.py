# -*- coding: utf-8 -*-
"""画布节点类型契约（node spec v1）：唯一真相源 + 校验 + 注册表。

一个节点类型 = 一段纯数据描述，四件事说清楚就够：

  id/label/kind   谁、叫什么、属于生成还是素材
  ports           能接什么、能吐什么（连线语义；v1 的连线只有 from/to，端口是可选的加法）
  fields          卡片上有哪些字段、什么类型、有没有范围（渲染与校验共用）
  caps            能不能生成、能不能装东西（能力位，决定工具栏出现哪些动作）

三类来源，一套校验：

  builtin     workflows/_spec/node_types.json。id 不带点，不可被覆盖。
  extension   <SIMPLE_HOME>/data/canvas-node-types/*.json，单文件单类型或 {types:[...]}。
  document    画布文档 nodeTypes 段带入的类型。**只在本进程内存里生效**，不落盘、
              不执行：导入别人的画布不该顺带往本机装东西。
  插件         manifest.nodes 声明的类型，随插件启停进出注册表。

兼容底线：类型描述只用来「认识」节点，不用来「裁剪」节点。未声明的字段一律原样
保留，遇到完全不认识的 type 也不丢数据 —— 兜底成 external 描述，卡片退到 generic。
"""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Optional

FORMAT = "storyboard-node-types"
VERSION = 1
# 禁用清单：与类型文件同目录，但以 . 开头（`_ext_files` 会跳过），所以它自己
# 不会被当成一个类型。为什么另起一个文件、而不是往声明里写 `disabled: true`：
#   * 导出包读的是扩展目录里的**原始声明**，改文件会让「导出与原件逐字一致」失效；
#   * 卸载就是删文件，禁用不该动文件内容 —— 两者必须是两件独立的事；
#   * 一份集中清单，用户手改、备份、排查都比翻 N 个 json 容易。
DISABLED_FILE = ".disabled.json"

ID_RE = re.compile(r"^[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*$")
KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,31}$")
EXT_PREFIX_RE = re.compile(r"^x-[a-z0-9-]{1,24}$")
ACTION_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")

KINDS = {"gen", "media", "asset"}
CARD_KINDS = {"video", "image", "audio", "text", "generic"}
PORT_KINDS = {"image", "video", "audio", "text", "any"}
CAPS = {"generate", "asset", "container", "passthrough"}
FIELD_TYPES = {"text", "textarea", "number", "int", "bool", "select",
               "media", "model", "aspect", "json"}

MAX_TYPES = 200
MAX_FIELDS = 24
MAX_PORTS = 8
MAX_OPTIONS = 32
PLUGIN_TTL = 3.0

_CACHE: dict[str, Any] = {}
_DOC_TYPES: dict[str, dict] = {}
_LOCK = threading.RLock()


class NodeSpecError(ValueError):
    """类型描述不合规。code 供上层翻译成 HTTP 400 的 detail.code。"""

    def __init__(self, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra

    def detail(self) -> dict:
        return {"code": self.code, "message": self.message, **self.extra}


# ---------------------------------------------------------------- 目录与缓存

def spec_path() -> Path:
    from . import config

    return Path(config.WORKFLOW_DIR) / "_spec" / "node_types.json"


def ext_dir() -> Path:
    from . import config

    return Path(config.DATA_DIR) / "canvas-node-types"


def _read_json(path: Path) -> Any:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _builtin_raw() -> dict:
    path = spec_path()
    try:
        stamp = f"{path}:{path.stat().st_mtime_ns}"
    except OSError as exc:
        raise NodeSpecError("spec_missing", f"节点类型目录缺失：{path}") from exc
    if _CACHE.get("builtin_stamp") != stamp:
        data = _read_json(path)
        if str(data.get("format") or "") != FORMAT:
            raise NodeSpecError("bad_format", f"node_types.json 的 format 必须是 {FORMAT}")
        _CACHE["builtin"] = [validate(item) for item in data.get("types") or []]
        _CACHE["builtin_stamp"] = stamp
    return {"types": _CACHE["builtin"], "version": VERSION}


def _ext_files() -> list[Path]:
    root = ext_dir()
    if not root.is_dir():
        return []
    return sorted(path for path in root.glob("*.json") if not path.name.startswith((".", "_")))


def _load_extensions() -> tuple[list[dict], list[dict], list[dict]]:
    """读扩展目录。坏文件只进 problems，不拖垮整张目录；能装上但界面不生效的进 warnings。"""
    rows: list[dict] = []
    problems: list[dict] = []
    warnings: list[dict] = []
    for path in _ext_files():
        try:
            raw = _read_json(path)
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            problems.append({"source": path.name, "reason": f"不是合法 JSON：{exc}"})
            continue
        decls = raw.get("types") if isinstance(raw, dict) and isinstance(raw.get("types"), list) \
            else ([raw] if isinstance(raw, dict) else [])
        for decl in decls:
            try:
                item = validate(decl)
                item["source"] = f"extension:{path.name}"
                rows.append(item)
                for row in lint(decl, item):
                    warnings.append({"source": item["source"], "id": item["id"], **row})
            except NodeSpecError as exc:
                problems.append({"source": path.name, "id": str(decl.get("id") or "")[:64],
                                 "reason": exc.message})
    return rows, problems, warnings


def _plugin_declarations() -> tuple[list[dict], list[dict], list[dict]]:
    """插件 manifest.nodes 声明的类型。随启停进出，停用即消失。"""
    now = time.monotonic()
    hit = _CACHE.get("plugin")
    if hit and now - hit[0] < PLUGIN_TTL:
        return hit[1], hit[2], hit[3]
    rows: list[dict] = []
    problems: list[dict] = []
    warnings: list[dict] = []
    try:
        from . import channel_plugins, plugin_spec

        registry = channel_plugins.read_registry()
        for rec in registry.get("plugins") or []:
            pid = str(rec.get("id") or "")
            if not pid or rec.get("removed") or not rec.get("enabled"):
                continue
            if pid in plugin_spec.BUILTIN_IDS:
                continue
            manifest = plugin_spec.manifest_of(pid)
            for decl in manifest.get("nodes") or []:
                try:
                    item = validate(decl, namespace=str(manifest.get("appid") or pid))
                    item["source"] = f"plugin:{pid}"
                    rows.append(item)
                    for row in lint(decl, item):
                        warnings.append({"source": item["source"], "id": item["id"], **row})
                except NodeSpecError as exc:
                    problems.append({"source": f"plugin:{pid}",
                                     "id": str(decl.get("id") or "")[:64],
                                     "reason": exc.message})
    except Exception as exc:  # noqa: BLE001  插件层任何异常都不该让画布打不开
        problems.append({"source": "plugin", "reason": f"插件节点声明读取失败：{exc}"})
    _CACHE["plugin"] = (now, rows, problems, warnings)
    return rows, problems, warnings


def reset_cache() -> None:
    """插件安装 / 卸载后清缓存，让新声明的类型立刻可见。"""
    with _LOCK:
        _CACHE.pop("plugin", None)


# ---------------------------------------------------------------- 禁用清单
#
# 「卸载」= 删文件，节点类型从此本机不认识（数据仍在画布文件里，重装即恢复）。
# 「禁用」= 文件一个字节都不动，只是不让它进注册表：菜单里看不到、建不出新节点、
#          已有的节点不再被接管（不会自动执行），但类型定义仍在磁盘上 ——
#          导出画布时照样把定义带走，换台机器装上就能用。
#
# 两者的差别只在「文件还在不在」，所以实现上必须让 disabled 参与合并、而不是在
# 读取阶段就把文件跳过 —— 否则 `embed()` 导不出被禁用类型，别人的机器只会收到空壳。

def _disabled_path() -> Path:
    return ext_dir() / DISABLED_FILE


def disabled_map() -> dict[str, dict]:
    """{type_id: {label, at}}。清单损坏时当空表：禁用状态坏了不该让画布打不开。"""
    path = _disabled_path()
    try:
        raw = _read_json(path)
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    items = raw.get("items") if isinstance(raw, dict) else None
    if not isinstance(items, dict):
        return {}
    out: dict[str, dict] = {}
    for key, meta in items.items():
        tid = str(key or "")[:64]
        if not ID_RE.match(tid):
            continue
        row = meta if isinstance(meta, dict) else {}
        out[tid] = {"label": str(row.get("label") or "")[:24],
                    "at": str(row.get("at") or "")[:32]}
    return out


def disabled_ids() -> set[str]:
    return set(disabled_map())


def set_disabled(type_id: str, on: bool, label: str = "") -> bool:
    """写入/撤销禁用。返回最终状态（on）。

    内置类型不给禁用 —— 基线的五个节点没有扩展文件，也没有「恢复」的意义；
    禁用清单也不做「先检查有没有装过」：先禁用、后装文件是合法顺序，
    装进来就自动是禁用状态（用户表达过「别让这个类型上架」的意图）。
    """
    tid = str(type_id or "").strip()
    if not ID_RE.match(tid) or len(tid) > 64:
        raise NodeSpecError("bad_id", f"类型 id 不合法：{tid[:64]}")
    if tid in builtin_ids():
        raise NodeSpecError("builtin_locked", "内置类型不能禁用")
    items = disabled_map()
    if on:
        prev = items.get(tid) or {}
        items[tid] = {"label": str(label or prev.get("label") or "")[:24],
                      "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    else:
        items.pop(tid, None)
    path = _disabled_path()
    try:
        if items:
            path.parent.mkdir(parents=True, exist_ok=True)
            body = {"format": FORMAT, "version": VERSION, "items": items}
            path.write_text(json.dumps(body, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
        elif path.is_file():
            path.unlink()          # 清单空了就删掉文件，别留一个空壳让人猜状态
    except OSError as exc:
        raise NodeSpecError("write_failed", f"写不进禁用清单：{exc}") from exc
    return on


# ---------------------------------------------------------------- 校验

def _field(raw: Any, index: int) -> dict:
    if not isinstance(raw, dict):
        raise NodeSpecError("bad_field", f"fields[{index}] 必须是对象")
    key = str(raw.get("key") or "").strip()
    if not KEY_RE.match(key):
        raise NodeSpecError("bad_field", f"fields[{index}] 的 key 不合法：{key[:40]}")
    kind = str(raw.get("type") or "text").lower()
    if kind not in FIELD_TYPES:
        raise NodeSpecError("bad_field", f"字段 {key} 的 type 只能是 {'/'.join(sorted(FIELD_TYPES))}")
    out = {"key": key, "type": kind, "label": str(raw.get("label") or key)[:24]}
    options = raw.get("options")
    if kind == "select":
        if not isinstance(options, list) or not options or len(options) > MAX_OPTIONS:
            raise NodeSpecError("bad_field", f"字段 {key} 是 select，必须给 1~{MAX_OPTIONS} 个 options")
        out["options"] = [str(item)[:60] for item in options]
    for src, dst in (("min", "min"), ("max", "max"), ("step", "step")):
        if raw.get(src) is not None:
            try:
                out[dst] = float(raw[src]) if kind != "int" else int(raw[src])
            except (TypeError, ValueError) as exc:
                raise NodeSpecError("bad_field", f"字段 {key} 的 {src} 不是数字") from exc
    if out.get("min") is not None and out.get("max") is not None and out["min"] > out["max"]:
        raise NodeSpecError("bad_field", f"字段 {key} 的 min 大于 max")
    if raw.get("multiple"):
        out["multiple"] = True
    if raw.get("required"):
        out["required"] = True
    # 字段旁的「动作按钮」：声明只说「这个字段配哪个动作」（action=audio-trim），
    # 具体做什么由前端动作注册表实现。放在这里归一化，而不是让前端读原始 JSON ——
    # 否则同一个声明经过 registry() 往返，action 会被白名单静默吃掉，按钮消失且不报错。
    act = str(raw.get("action") or "").strip().lower()
    if act:
        if not ACTION_RE.match(act):
            raise NodeSpecError("bad_field",
                                f"字段 {key} 的 action 只能是小写字母/数字/连字符：{act[:32]}")
        out["action"] = act
        if raw.get("actionLabel"):
            out["actionLabel"] = str(raw["actionLabel"])[:8]
        if raw.get("actionTitle"):
            out["actionTitle"] = str(raw["actionTitle"])[:80]
    if raw.get("default") is not None:
        out["default"] = raw["default"]
    if raw.get("note"):
        out["note"] = str(raw["note"])[:200]
    return out


def _ports(raw: Any) -> dict:
    if raw is None:
        return {"in": ["any"], "out": ["any"]}
    if not isinstance(raw, dict):
        raise NodeSpecError("bad_ports", "ports 必须是 {in:[], out:[]}")
    out = {}
    for side in ("in", "out"):
        rows = raw.get(side) or []
        if not isinstance(rows, list) or len(rows) > MAX_PORTS:
            raise NodeSpecError("bad_ports", f"ports.{side} 必须是数组，且不超过 {MAX_PORTS} 项")
        for item in rows:
            if str(item) not in PORT_KINDS:
                raise NodeSpecError("bad_ports",
                                    f"ports.{side} 只能是 {'/'.join(sorted(PORT_KINDS))}")
        out[side] = [str(item) for item in rows]
    return out


def validate(raw: Any, namespace: str = "") -> dict:
    """把一条类型声明归一化。Fail-loud：写错一处就给能照着改的中文原因。"""
    if not isinstance(raw, dict):
        raise NodeSpecError("bad_type", "节点类型声明必须是对象")
    tid = str(raw.get("id") or "").strip()
    if not ID_RE.match(tid) or len(tid) > 64:
        raise NodeSpecError("bad_id", f"type id 只能用小写字母/数字/./_/-：{tid[:64]}")
    builtin = "." not in tid
    if builtin and namespace:
        raise NodeSpecError("bad_id", f"扩展类型的 id 必须带命名空间（如 {namespace}.{tid}）")
    if not builtin and namespace and not tid.startswith(namespace + "."):
        raise NodeSpecError("bad_id", f"类型 {tid} 必须以 {namespace}. 开头")
    kind = str(raw.get("kind") or "gen").lower()
    if kind not in KINDS:
        raise NodeSpecError("bad_kind", f"{tid} 的 kind 只能是 {'/'.join(sorted(KINDS))}")
    card = str(raw.get("card") or "generic").lower()
    if card not in CARD_KINDS:
        raise NodeSpecError("bad_card", f"{tid} 的 card 只能是 {'/'.join(sorted(CARD_KINDS))}")
    caps = raw.get("caps") or []
    if not isinstance(caps, list) or not set(str(item) for item in caps) <= CAPS:
        raise NodeSpecError("bad_caps", f"{tid} 的 caps 只能是 {'/'.join(sorted(CAPS))}")
    fields_raw = raw.get("fields") or []
    if not isinstance(fields_raw, list) or len(fields_raw) > MAX_FIELDS:
        raise NodeSpecError("bad_field", f"{tid} 的 fields 必须是数组，且不超过 {MAX_FIELDS} 项")
    fields = [_field(item, i) for i, item in enumerate(fields_raw)]
    seen = set()
    for item in fields:
        if item["key"] in seen:
            raise NodeSpecError("bad_field", f"{tid} 的字段重复：{item['key']}")
        seen.add(item["key"])
    unknown = [key for key in raw if key not in
               {"id", "label", "kind", "card", "ports", "caps", "fields", "note",
                "version", "since", "source", "external", "resource", "ui", "runtime", "modes",
                "slots", "resource_label", "resource_chain"} and not EXT_PREFIX_RE.match(str(key))]
    if unknown:
        raise NodeSpecError("bad_type", f"{tid} 有未声明的顶层字段：{sorted(unknown)}（扩展键用 x- 前缀）")
    resource = str(raw.get("resource") or "").strip()
    if resource and not ID_RE.match(resource):
        raise NodeSpecError("bad_resource", f"{tid} 的 resource 必须是资源类 id（小写字母/数字/./_/-）")
    out = {
        "id": tid,
        "label": str(raw.get("label") or tid)[:24],
        "kind": kind,
        "resource": resource,
        "card": card,
        "ports": _ports(raw.get("ports")),
        "caps": [item for item in CAPS if item in {str(c) for c in caps}],
        "fields": fields,
        "version": int(raw.get("version") or VERSION),
        "note": str(raw.get("note") or "")[:200],
    }
    # x- 前缀是留给实现方自己的说明键（渲染方式、图标、初始正文……）。
    # 校验只挡「拼错的正式字段名」，这些键必须原样带到前端，否则声明白写。
    for key, value in raw.items():
        if EXT_PREFIX_RE.match(str(key)) and str(key) not in out:
            out[str(key)] = value
    out.update(_contract(raw, tid, fields))
    return out


def _contract(raw: dict, tid: str, fields: list[dict]) -> dict:
    """自定义节点的 ui（界面）/ runtime（怎么调）两段，交给资源层校验。"""
    out = {}
    for key, validate_fn in (("ui", "validate_ui"), ("runtime", "validate_runtime"),
                             ("modes", "validate_modes")):
        if raw.get(key) is None:
            continue
        try:
            from . import resource_spec

            out[key] = getattr(resource_spec, validate_fn)(raw[key])
        except NodeSpecError:
            raise
        except Exception as exc:  # noqa: BLE001  资源层报错统一翻成类型声明的错
            code = getattr(exc, "code", "bad_" + key)
            message = getattr(exc, "message", str(exc))
            raise NodeSpecError(code, f"{tid} 的 {key} 不合规：{message}") from exc
    # bind 里的 params.* 必须是声明过的字段：绑了却不在界面上，用户没法填，等于静默丢参数
    declared = {item["key"] for item in fields}
    for key in (out.get("runtime") or {}).get("bind") or {}:
        param = str(key)[len("params."):].split("[")[0]
        if str(key).startswith("params.") and param not in declared:
            raise NodeSpecError("bad_bind", f"{tid} 的 runtime.bind 引用了未声明的字段 {param}")
    return out


def annotated(item: dict) -> dict:
    """把资源类与展开后的槽位挂到类型描述上：前端拿一份目录就知道「这是哪种资源」。"""
    try:
        from . import resource_spec

        return resource_spec.annotate(item)
    except Exception:  # noqa: BLE001  资源模型缺失不该让节点目录整体不可用
        return item


# ---------------------------------------------------------------- 注册表

def builtin_ids() -> set[str]:
    return {item["id"] for item in _builtin_raw()["types"]}


def external(type_id: str) -> dict:
    """完全不认识的节点：不猜语义，只保证能显示、能量、能原样带走。"""
    return {
        "id": str(type_id or "")[:64], "label": str(type_id or "未知节点")[:24],
        "kind": "gen", "card": "generic", "ports": {"in": ["any"], "out": ["any"]},
        "caps": [], "fields": [], "version": VERSION, "external": True,
        "note": "本机没有这个节点类型的定义；数据原样保留，导出仍会带上。",
    }


def _merge() -> tuple[dict[str, dict], list[dict], list[dict]]:
    builtin, problems = _builtin_raw()["types"], []
    merged = {item["id"]: {**item, "source": "builtin"} for item in builtin}
    ext_rows, ext_problems, ext_warnings = _load_extensions()
    plugin_rows, plugin_problems, plugin_warnings = _plugin_declarations()
    # 禁用不在这里跳过文件：打标记进 merged，由 registry()/describe() 在出口过滤。
    # 这样 embed()（导出内嵌类型）、get()（单查）仍看得到定义，禁用不等于「数据丢失」。
    disabled = disabled_map()
    for row in ext_rows + plugin_rows:
        if row["id"] in merged and merged[row["id"]].get("source") == "builtin":
            problems.append({"source": row.get("source", ""), "id": row["id"],
                             "reason": "内置类型 id 不可覆盖，已忽略"})
            continue
        if row["id"] in disabled:
            row = {**row, "disabled": True,
                   "disabled_at": disabled[row["id"]].get("at", "")}
        merged[row["id"]] = row
    with _LOCK:
        for tid, row in _DOC_TYPES.items():
            merged.setdefault(tid, row)
    return merged, problems + ext_problems + plugin_problems, ext_warnings + plugin_warnings


def types() -> dict[str, dict]:
    return _merge()[0]


def get(type_id: str) -> dict:
    hit = types().get(str(type_id or ""))
    return annotated(hit) if hit else annotated(external(type_id))


def registry() -> dict:
    merged, problems, warnings = _merge()
    usable = [item for item in merged.values() if not item.get("disabled")]
    rows = sorted(usable, key=lambda item: (item.get("source") != "builtin", item["id"]))
    return {"format": FORMAT, "version": VERSION,
            "types": [annotated(item) for item in rows], "problems": problems,
            "warnings": warnings,
            "disabled": _disabled_rows(merged),
            "sources": {"builtin": spec_path().as_posix(),
                        "extensions": ext_dir().as_posix()}}


def _disabled_rows(merged: dict[str, dict]) -> list[dict]:
    """禁用中的类型（带名字，界面要能列出来给「恢复」按钮用）。"""
    out = [{"id": item["id"], "label": item.get("label") or item["id"],
            "source": item.get("source", ""), "at": item.get("disabled_at", "")}
           for item in merged.values() if item.get("disabled")]
    return sorted(out, key=lambda row: row["id"])


def describe(type_ids: Optional[Iterable[str]] = None) -> dict:
    """给前端/CLI 的类型目录；传 type_ids 时只回这些，外加「有没有定义」的判定。

    禁用的类型不在 types 里（前端因此建不出新节点），但仍算「有定义」：
    放在 missing 里会让前端以为这台机器丢了类型，转而提示「请先安装」。
    """
    merged, problems, warnings = _merge()
    wanted = {str(item) for item in (type_ids or []) if str(item)}
    rows = [annotated(item) for tid, item in merged.items()
            if (not wanted or tid in wanted) and not item.get("disabled")]
    missing = sorted(tid for tid in wanted if tid not in merged) if wanted else []
    return {"format": FORMAT, "version": VERSION, "types": rows,
            "missing": missing, "problems": problems, "warnings": warnings,
            "disabled": _disabled_rows(merged)}


def used_ids(nodes: Iterable[Any]) -> list[str]:
    """一张画布用到了哪些节点类型（导出内嵌、导入体检都用它）。"""
    out = set()
    for node in nodes or []:
        if isinstance(node, dict):
            tid = str(node.get("type") or "").strip()
            if tid:
                out.add(tid)
    return sorted(out)


def embed(type_ids: Iterable[str]) -> list[dict]:
    """导出时内嵌「非内置」的类型定义：带着走，别处才认得出这些节点。"""
    merged = _merge()[0]
    out = []
    for tid in sorted({str(item) for item in (type_ids or []) if str(item)}):
        row = merged.get(tid)
        if row is None:
            out.append({"id": tid, "label": tid, "kind": "gen", "card": "generic",
                        "ports": {"in": ["any"], "out": ["any"]}, "caps": [],
                        "fields": [], "external": True})
            continue
        if row.get("source") == "builtin":
            continue
        # source / disabled 是本机运行态，不是类型契约：写进包里会让 validate
        # 报「未声明的顶层字段」，别的机器也装不上。禁用状态跟着本机走，不随包传播。
        out.append({key: value for key, value in row.items()
                    if key not in ("source", "disabled", "disabled_at")})
    return out


# ---------------------------------------------------------------- 声明自检
#
# 校验（validate）挡的是「装不上的」；这里管的是另一半：**能装上、但界面上不会
# 按预期生效**的。这类问题以前一律静默通过 —— 分组写成 ui.groups 的结果是六个参数
# 一个都不显示，而 problems 里空空如也；用户只能靠肉眼发现「我明明写了啊」。
#
# 所以这些项一律不拒绝安装（声明本身合法），只作为 warnings 随目录/安装接口下发。

def lint(raw: Any, item: Optional[dict] = None) -> list[dict]:
    """一条类型声明的非致命问题。每条 {level, scope, message}，warn 才是需要看的。"""
    if not isinstance(raw, dict):
        return []
    decl = item if isinstance(item, dict) else {}
    fields = {str(f.get("key") or "") for f in (decl.get("fields") or []) if isinstance(f, dict)}
    if not fields:
        fields = {str(f.get("key") or "") for f in (raw.get("fields") or []) if isinstance(f, dict)}
    fields.discard("")
    out: list[dict] = []

    def add(level: str, scope: str, message: str) -> None:
        out.append({"level": level, "scope": scope, "message": message})

    ui = raw.get("ui") if isinstance(raw.get("ui"), dict) else {}
    if ui:
        has_sections = ui.get("sections") is not None
        has_groups = ui.get("groups") is not None
        if has_sections and has_groups:
            add("warn", "ui", "同时写了 sections 与 groups：按 sections 生效，groups 被忽略")
        rows = ui.get("sections") if has_sections else ui.get("groups")
        alias = "sections" if has_sections else "groups"
        if isinstance(rows, list) and rows:
            seen: set[str] = set()
            unknown: set[str] = set()
            label_titled = 0
            for sec in rows:
                if not isinstance(sec, dict):
                    continue
                for key in sec.get("fields") or []:
                    key = str(key)
                    if fields and key not in fields:
                        unknown.add(key)
                    seen.add(key)
                if "label" in sec and "title" not in sec:
                    label_titled += 1
            if label_titled:
                add("info", alias, f"{label_titled} 组用 label 写组名：已按 title 生效"
                                   "（正式写法是 title，写它以后不用再猜）")
            if unknown:
                add("warn", alias, "分组引用了没有声明的字段：" + "、".join(sorted(unknown)))
            if fields:
                rest = sorted(fields - seen)
                if rest:
                    add("warn", alias,
                        "这些字段没被任何分组引用，界面会把它们补到「其他」：" + "、".join(rest))
        elif fields:
            add("warn", "ui", "ui 里没有分组：界面按字段声明顺序平铺")
    caps = {str(c) for c in (raw.get("caps") or [])}
    kind = str(raw.get("kind") or "gen")
    if kind == "asset" and "generate" in caps:
        add("warn", "kind", "kind=asset 却声明了 generate 能力：素材卡不会被坞接管生成，二选一")
    # 字段动作（action）：按钮由前端动作注册表实现，这里只能查「声明自身讲不讲得通」。
    # 漏 actionLabel 的按钮会显示「…」，看着像坏了；配在开关/下拉上则根本没有可编辑的值。
    rows = [f for f in (raw.get("fields") or []) if isinstance(f, dict)]
    blind = [str(f.get("key")) for f in rows if f.get("action") and not f.get("actionLabel")]
    if blind:
        add("info", "action", "这些字段有 action 却没写 actionLabel，按钮会显示「…」："
                              + "、".join(blind))
    weird = [str(f.get("key")) for f in rows
             if f.get("action") and str(f.get("type") or "text").lower() in ("bool", "select")]
    if weird:
        add("warn", "action", "这些字段是开关/下拉，配动作按钮没有意义：" + "、".join(weird))
    return out


def register_document(decls: Any) -> dict:
    """导入画布自带的类型定义。只在内存生效：不落盘、不执行、重启即忘。"""
    report = {"accepted": [], "rejected": [], "external": [], "total": 0}
    if not isinstance(decls, list):
        return report
    if len(decls) > MAX_TYPES:
        decls = decls[:MAX_TYPES]
    report["total"] = len(decls)
    known = builtin_ids()
    disabled = disabled_map()
    with _LOCK:
        for decl in decls:
            try:
                item = validate(decl)
            except NodeSpecError as exc:
                report["rejected"].append({"id": str(decl.get("id") or "")[:64],
                                           "reason": exc.message})
                continue
            if item["id"] in known or _DOC_TYPES.get(item["id"], {}).get("source") == "builtin":
                report["rejected"].append({"id": item["id"], "reason": "内置类型 id 不可覆盖"})
                continue
            # 用户禁用过这个类型：文档自带的定义不能绕过他做的决定，否则「禁用了
            # 但打开别人的画布又跑起来」，禁用就成了摆设。
            if item["id"] in disabled:
                report["rejected"].append({"id": item["id"],
                                           "reason": "这个类型已被禁用；先在「添加节点」里恢复再导入"})
                continue
            item["source"] = "document"
            _DOC_TYPES.setdefault(item["id"], item)
            report["accepted"].append(item["id"])
    return report


def reset_document_types() -> None:
    with _LOCK:
        _DOC_TYPES.clear()


def note_unknown(type_ids: Iterable[str]) -> list[str]:
    """导入后仍有定义的缺口：这些类型会被当外部节点渲染，但不影响保存。"""
    merged = _merge()[0]
    return sorted({str(item) for item in (type_ids or []) if str(item) and str(item) not in merged})
