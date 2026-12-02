# -*- coding: utf-8 -*-
"""内置 ComfyUI 模型的能力画像：按「配置」声明动作 / 角色 / 上限，不写厂商分支。

为什么单独一层：内置 ComfyUI 的模型是**用户上传的工作流**，参数由工作流契约自动反推
（`workflow_spec`），但契约只说明「能传什么」，不说明「这次生成是什么动作、这张图在动作里
算什么角色」。这一层补的就是这句话，形式是 `workflows/_spec/capability_profiles.json`
（唯一真相源），代码只做匹配与合并。

三档来源，任何时候都能看出这句结论是怎么来的：
  profile   人工核对过的画像（`profiles[]`，带 verified 日期）
  contract  没登记时按契约里出现的标准变量推断（`fallback`），标「按契约推断」
  user      用户在模型接入页显式写了 `capabilities.ops`，永远最优先
所以本模块**不发明能力**，也不覆盖用户声明；只补空缺，并把来源写进 `capabilities.ops_source`。

为什么模板键是工作流而不是模型
--------------------------------
内置 ComfyUI 的「模型」本来就是用户上传的工作流：同名 checkpoint 配不同节点图，
能力完全不同。所以这张表的键取工作流标识，参数只在这里声明一次——若同时在
编辑器侧再维护一份「比例/时长」清单，两份迟早对不上，而参数真值始终在工作流契约里。
"""
from __future__ import annotations

import fnmatch
import json
from pathlib import Path
from typing import Any, Iterable, Optional

from . import config, ops as ops_def

_SPEC_NAME = "capability_profiles.json"
_DOC_CACHE: dict[str, Any] = {}
_CONTRACT_CACHE: dict[str, tuple[int, dict]] = {}


def spec_path() -> Path:
    return Path(config.WORKFLOW_DIR) / "_spec" / _SPEC_NAME


def _empty(errors: Optional[list[str]] = None) -> dict:
    return {"spec_version": 0, "applies_to": [], "role_of_var": {}, "fallback": {},
            "profiles": [], "errors": list(errors or [])}


def doc() -> dict:
    """整份配置（按 mtime 失效）。坏文件不抛异常：目录接口不该因为一份配置打不开而 500。"""
    path = spec_path()
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return _empty([f"缺少能力画像配置：{path}"])
    cached = _DOC_CACHE.get("doc")
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        with open(path, "r", encoding="utf-8") as handle:
            raw = json.load(handle) or {}
    except (OSError, ValueError) as err:
        data = _empty([f"能力画像配置读不出来：{err}"])
        _DOC_CACHE["doc"] = (stamp, data)
        return data
    data = _empty()
    data.update({key: raw.get(key) for key in ("spec_version", "applies_to", "role_of_var", "fallback")})
    data["spec_version"] = int(raw.get("spec_version") or 0)
    data["applies_to"] = [str(item) for item in raw.get("applies_to") or []]
    data["role_of_var"] = {str(k): str(v) for k, v in (raw.get("role_of_var") or {}).items()}
    data["fallback"] = {str(k): dict(v or {}) for k, v in (raw.get("fallback") or {}).items()}
    profiles, errors = [], []
    for item in raw.get("profiles") or []:
        clean, problem = _clean_profile(item)
        if clean:
            profiles.append(clean)
        if problem:
            errors.append(problem)
    data["profiles"] = profiles
    data["errors"] = errors
    _DOC_CACHE["doc"] = (stamp, data)
    return data


def _clean_profile(item: Any) -> tuple[dict, str]:
    """单条画像的宽容校验：不认识的 op 剔掉但要留话，缺 id 整条丢弃。"""
    if not isinstance(item, dict):
        return {}, f"画像条目不是对象：{item!r}"
    pid = str(item.get("id") or "").strip()
    if not pid:
        return {}, "画像条目缺 id"
    declared = item.get("ops")
    known = ops_def.normalize(declared)
    unknown = ops_def.unknown(declared)
    match = item.get("match") if isinstance(item.get("match"), dict) else {}
    clean = {
        "id": pid,
        "title": str(item.get("title") or pid),
        "match": {
            "workflow": [str(x).lower() for x in match.get("workflow") or []],
            "label": [str(x).lower() for x in match.get("label") or []],
        },
        "ops": known,
        "roles": dict(item.get("roles") or {}) if isinstance(item.get("roles"), dict) else {},
        "limits": dict(item.get("limits") or {}) if isinstance(item.get("limits"), dict) else {},
        "output": str(item.get("output") or ""),
        "note": str(item.get("note") or ""),
        "verified": str(item.get("verified") or ""),
    }
    problem = f"画像 {pid} 声明了不认识的动作：{'、'.join(unknown)}" if unknown else ""
    return clean, problem


# ---------------------------------------------------------------- 匹配

def resolve(row: dict) -> Optional[dict]:
    """这条模型用哪份画像：显式 `capability_profile` > 工作流名 > 显示名。"""
    data = doc()
    explicit = str((row or {}).get("capability_profile") or "").strip()
    if explicit:
        for item in data["profiles"]:
            if item["id"] == explicit:
                return item
        return None
    stem = Path(str(row.get("workflow") or "")).stem.lower()
    label = str(row.get("label") or row.get("name") or "").lower()
    for item in data["profiles"]:
        patterns = item["match"]["workflow"]
        if stem and any(fnmatch.fnmatchcase(stem, pat) for pat in patterns):
            return item
    for item in data["profiles"]:
        patterns = item["match"]["label"]
        if label and any(fnmatch.fnmatchcase(label, pat) for pat in patterns):
            return item
    return None


# ---------------------------------------------------------------- 契约里的变量

def _contract(workflow: str) -> dict:
    """工作流契约暴露了哪些标准变量、产物是什么类别。读不到就给空，不让目录失败。"""
    name = str(workflow or "")
    if not name:
        return {"vars": [], "kind": ""}
    try:
        from .workflows import path_of
        path = path_of(name)
        stamp = path.stat().st_mtime_ns
    except Exception:  # noqa: BLE001 - 工作流缺失/路径异常都走「没契约」这一档
        return {"vars": [], "kind": ""}
    cached = _CONTRACT_CACHE.get(name)
    if cached and cached[0] == stamp:
        return cached[1]
    names: list[str] = []
    try:
        from . import workflow_spec
        spec = workflow_spec.load(name)
        names = list((spec.get("entries") or {}).keys())
    except Exception:  # noqa: BLE001 - 老 v1 契约或坏配置：当作没声明标准变量
        names = []
    info = {"vars": names, "kind": _output_kind(path)}
    _CONTRACT_CACHE[name] = (stamp, info)
    return info


def _output_kind(path: Path) -> str:
    """产物类别取自契约的 outputs.primary.kind（图片/视频/音频），没有就留空交给下游猜。"""
    cfg = path.with_name(path.stem + ".config.json")
    try:
        with open(cfg, "r", encoding="utf-8") as handle:
            data = json.load(handle) or {}
    except (OSError, ValueError):
        return ""
    primary = (data.get("outputs") or {}).get("primary")
    return str((primary or {}).get("kind") or "") if isinstance(primary, dict) else ""


# ---------------------------------------------------------------- 变量 → 角色 / 上限

def roles_for(names: Iterable[str]) -> dict[str, list[str]]:
    """按 `role_of_var` 把标准变量归到素材角色。支持 `ref_image_*` 这种通配。"""
    table = doc()["role_of_var"]
    roles: dict[str, list[str]] = {}
    for name in names or []:
        for pattern, role in table.items():
            if fnmatch.fnmatchcase(str(name), pattern):
                roles.setdefault(role, []).append(str(name))
                break
    for vars_ in roles.values():
        vars_.sort()
    return roles


def _merge_roles(base: dict[str, list[str]], overrides: dict) -> dict[str, list[str]]:
    """画像里的 `roles` 覆盖推断值：给字符串/数组＝换变量，给空数组/None＝这个角色不要。

    只覆盖不扩权：画像说「没有首帧槽」就真的没有，哪怕契约里恰好有个 first_frame 变量。
    """
    out = {role: list(vars_) for role, vars_ in base.items()}
    for role, value in overrides.items():
        if value in (None, [], "", {}):
            out.pop(str(role), None)
            continue
        if isinstance(value, str):
            out[str(role)] = [value]
        elif isinstance(value, (list, tuple)):
            out[str(role)] = [str(item) for item in value]
        elif isinstance(value, dict):
            vars_ = value.get("vars") or value.get("columns") or []
            out[str(role)] = [str(item) for item in vars_] if vars_ else out.get(str(role), [])
    return out


def _derived_limits(roles: dict[str, list[str]]) -> dict:
    """素材上限按角色实际能挂几个算：0 也要写，前端才能明确拒绝而不是提交后失败。"""
    limits: dict[str, int] = {}
    for role, vars_ in roles.items():
        accept = ops_def.ROLE_ACCEPT.get(role, "image")
        if accept == "image":
            limits["maxImageReferences"] = limits.get("maxImageReferences", 0) + len(vars_)
        elif accept == "video":
            limits["maxVideoReferences"] = limits.get("maxVideoReferences", 0) + len(vars_)
        elif accept == "audio":
            limits["maxAudioReferences"] = limits.get("maxAudioReferences", 0) + len(vars_)
    if not roles:
        limits.setdefault("maxImageReferences", 0)
    return limits


def fallback_ops(kind: str, roles: dict[str, list[str]]) -> list[str]:
    """没登记画像时，按「产物 + 有哪些角色」推动作。规则本身也是数据（`fallback`）。"""
    rules = doc()["fallback"].get(str(kind or "")) or {}
    if not rules:
        return []
    if kind == "video":
        if "last_frame" in roles and rules.get("with_last_frame"):
            return [rules["with_last_frame"]]
        if "first_frame" in roles and rules.get("with_first_frame"):
            return [rules["with_first_frame"]]
        if "source" in roles and rules.get("with_source"):
            return [rules["with_source"]]
    if kind == "image" and "source" in roles and rules.get("with_source"):
        return [rules["with_source"]]
    return [rules["default"]] if rules.get("default") else []


# ---------------------------------------------------------------- 挂到条目上

def apply(row: dict) -> Optional[dict]:
    """给内置 ComfyUI 条目补 `capabilities.ops / roles / limits`，返回画像摘要。

    用户已声明 `capabilities.ops` 时只补角色与上限，不动动作——接入页写下的声明优先，
    这是 `provider_store.upsert_model` 的既有语义，不能在这一层偷偷改。
    """
    if not isinstance(row, dict):
        return None
    provider = str(row.get("provider") or "")
    data = doc()
    if provider not in data["applies_to"] and not row.get("capability_profile"):
        return None
    profile = resolve(row)
    contract = _contract(str(row.get("workflow") or ""))
    if not profile and not contract["vars"]:
        # 既没画像、契约也读不出来：这里什么都不该说。交给 `capability.derive()` 按分类推导，
        # 并老实标「推导」——把猜的结论写成「按契约推断」比不写更坏。
        return None
    kind = str((profile or {}).get("output") or contract["kind"] or row.get("capability") or "")
    roles = roles_for(contract["vars"])
    if profile and profile["roles"]:
        roles = _merge_roles(roles, profile["roles"])
    auto_ops = ops_def.normalize((profile or {}).get("ops")) or fallback_ops(kind, roles)
    caps = dict(row.get("capabilities") or {}) if isinstance(row.get("capabilities"), dict) else {}
    declared = ops_def.normalize(caps.get("ops"))
    if declared:
        used, source = declared, str(caps.get("ops_source") or "user")
    else:
        used = auto_ops
        source = "profile" if (profile and profile["ops"]) else "contract"
    caps["ops"] = used
    caps["ops_source"] = source
    # 契约读不出来、也没有画像时，**不写** roles/limits：写上 maxImageReferences=0 会让
    # 一张本来能挂参考图的工作流在预检里被判「用不到素材」，比不声明更坏。
    if profile or contract["vars"]:
        limits = _derived_limits(roles)
        limits.update((profile or {}).get("limits") or {})
        caps["roles"] = roles
        caps["limits"] = limits
    row["capabilities"] = caps
    return {
        "profile": (profile or {}).get("id") or "",
        "title": (profile or {}).get("title") or "",
        "ops": used,
        "ops_label": [ops_def.label_of(op) for op in used],
        "roles": caps.get("roles") or {},
        "limits": caps.get("limits") or {},
        "source": source,
        "note": (profile or {}).get("note") or "",
        "verified": (profile or {}).get("verified") or "",
    }


def catalog() -> dict:
    """给接口/前端的一份只读清单：配置本身 + 每条画像的动作中文名。"""
    data = doc()
    profiles = []
    for item in data["profiles"]:
        row = dict(item)
        row["ops_label"] = [ops_def.label_of(op) for op in item["ops"]]
        profiles.append(row)
    return {
        "spec_version": data["spec_version"],
        "applies_to": data["applies_to"],
        "role_of_var": data["role_of_var"],
        "fallback": data["fallback"],
        "profiles": profiles,
        "errors": data["errors"],
    }
