# -*- coding: utf-8 -*-
"""内置厂商预设：一张表决定「新建连接先挑哪家」。

为什么要有这一层
----------------
以前新建一条连接要手填六件事：根地址、认证方式、头名、前缀、接线策略、领域。
其中五件对同一家厂商永远是同一份值——每家抄一遍，抄错一个字的表现是「连不上」，
而错误提示只会说 401/404，看不出是自己抄错了。这一层把「这家是谁、地址在哪、
怎么鉴权、默认干什么」收进 `workflows/_spec/vendors.json`（唯一真相源，
加一家 = 加一条），界面只负责渲染。

三条不能破的规矩
----------------
1. **预设 ≠ 已验证**。`models` 里那几行是**内置候选**，落盘时目录来源只能写
   `static_unverified`；只有真问过厂商 `/models` 才允许写 `remote`。
2. **只做读**。本模块不写 `providers.json`、不碰凭据——落盘一律走
   `/api/provider-wizard/commit` 那一条路（AGENTS 13.5），免得两个写入口
   各长一套规则。
3. **配置写错不许白屏**。单条厂商字段不合法就跳过并在 `errors` 里点名，
   列表照常返回（与 `capability_profile.doc()` 同一口径）。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from . import (capability, config, domains as domains_mod, ops as ops_def,
               provider_policies, provider_store)

SPEC_NAME = "vendors.json"
VALID_AUTH = ("header", "query", "none")
_CACHE: dict[str, Any] = {}


def spec_path() -> Path:
    return Path(config.WORKFLOW_DIR) / "_spec" / SPEC_NAME


def _empty(errors: Optional[list[str]] = None) -> dict:
    return {"spec_version": 0, "updated": "", "note": "", "vendors": [],
            "errors": list(errors or [])}


def doc() -> dict:
    """整份配置（按 mtime 失效，存盘即生效）。坏文件不抛异常。"""
    path = spec_path()
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return _empty([f"缺少厂商预设：{path}"])
    cached = _CACHE.get("doc")
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        raw = json.loads(path.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError) as err:
        data = _empty([f"厂商预设读不出来：{err}"])
        _CACHE["doc"] = (stamp, data)
        return data
    out = _empty()
    out["spec_version"] = int(raw.get("spec_version") or 0)
    out["updated"] = str(raw.get("updated") or "")
    out["note"] = str(raw.get("note") or "")
    seen: set[str] = set()
    for item in raw.get("vendors") or []:
        vendor, error = _clean_vendor(item)
        if vendor is None:
            out["errors"].append(error)
            continue
        if vendor["id"] in seen:
            out["errors"].append(f"厂商 id 重复，已跳过后一条：{vendor['id']}")
            continue
        seen.add(vendor["id"])
        out["vendors"].append(vendor)
    _CACHE["doc"] = (stamp, out)
    return out


def _clean_site(raw: Any) -> Optional[dict]:
    if not isinstance(raw, dict):
        return None
    base = str(raw.get("base") or "").strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        return None
    return {"id": str(raw.get("id") or "").strip()[:20],
            "label": str(raw.get("label") or "").strip()[:24] or base,
            "base": base}


def _clean_auth(raw: Any) -> dict:
    src = raw if isinstance(raw, dict) else {}
    mode = str(src.get("mode") or "header").strip().lower()
    if mode not in VALID_AUTH:
        mode = "header"
    return {"mode": mode,
            "header": str(src.get("header") or "Authorization").strip()[:64],
            "prefix": str(src.get("prefix") if src.get("prefix") is not None else "Bearer "),
            "query": str(src.get("query") or "api_key").strip()[:64]}


def _clean_vendor(raw: Any) -> tuple[Optional[dict], str]:
    """一条厂商的校验与归一：返回 (厂商, 错误说明)。"""
    if not isinstance(raw, dict):
        return None, "厂商条目不是对象，已跳过"
    try:
        vid = provider_store.clean_id(str(raw.get("id") or "").strip(), "vendor id")
    except provider_store.StoreError as exc:
        return None, f"厂商 id 不合法：{exc}"
    sites = [site for site in (_clean_site(s) for s in (raw.get("sites") or [])) if site]
    if not sites:
        return None, f"厂商 {vid} 没有可用的 API 地址（sites[].base 必须是 http/https）"
    policy_id = str(raw.get("policy_id") or provider_policies.DEFAULT_POLICY).strip()
    if policy_id not in provider_policies.POLICIES:
        return None, f"厂商 {vid} 的 policy_id 不认识：{policy_id}"
    models: list[dict] = []
    for item in raw.get("models") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        models.append({"name": name,
                       "label": str(item.get("label") or name).strip()[:80],
                       "capability": str(item.get("capability") or "").strip().lower()})
    return {
        "id": vid,
        "label": str(raw.get("label") or vid).strip()[:60],
        "abbr": str(raw.get("abbr") or vid[:2]).strip()[:4],
        "tone": str(raw.get("tone") or "info").strip()[:16],
        "desc": str(raw.get("desc") or "").strip()[:120],
        "policy_id": policy_id,
        "domains": domains_mod.normalize(raw.get("domains")),
        "auth": _clean_auth(raw.get("auth")),
        "console": str(raw.get("console") or "").strip()[:300],
        "docs": str(raw.get("docs") or "").strip()[:300],
        "note": str(raw.get("note") or "").strip()[:400],
        "sites": sites,
        "models": models,
    }, ""


def vendors() -> list[dict]:
    return [dict(row) for row in doc()["vendors"]]


def get(vendor_id: str) -> Optional[dict]:
    want = str(vendor_id or "").strip().lower()
    for row in doc()["vendors"]:
        if row["id"] == want:
            return dict(row)
    return None


def site_of(vendor: dict, site_id: str = "") -> dict:
    """取站点；不指定或失效就回落到第一条（配置里站点顺序即优先级）。"""
    sites = (vendor or {}).get("sites") or []
    if not sites:
        return {}
    want = str(site_id or "").strip()
    for row in sites:
        if row.get("id") == want:
            return dict(row)
    return dict(sites[0])


def group_of(policy_id: str) -> str:
    """策略在模型菜单里的分组（「对话」/「生成」）：分类猜不出来时拿它兜底。"""
    policy = provider_policies.get(policy_id)
    return str((policy.get("menu") or {}).get("group") or "")


def classify_one(name: str, *, group: str = "", capability_hint: str = "",
                 taken: tuple = ()) -> dict:
    """一个厂商型号名 → 界面能直接渲染的行（id / 用途 / 能力 / 动作标签）。

    分类口径直接借 `capability.declare`（名字优先、分组兜底），**不另写一套**：
    两套分类器的表现是「列表里标视频、落盘后成图片」，而两边都不报错。
    分类结果顺带给两轴（用途 + 能力），向导按用途分组、按能力勾选，不再让
    用户在同一个列表里靠猜「这个到底能不能进助手」。
    """
    cap = str(capability_hint or "").strip().lower()
    if cap not in provider_store.VALID_CAPABILITIES:
        cap = capability.guess_capability(name, group=group)
    slug = capability.unique_slug(name, taken)
    ops = ops_def.derive(cap)
    kinds = list(domains_mod.DOMAIN_IDS) if cap == "multimodal" else [cap]
    uses = (["chat", "generate"] if cap == "multimodal"
            else domains_mod.uses_of({"capability": cap, "kinds": kinds}))
    return {"name": name, "id": slug, "label": name[:80],
            "capability": cap, "capability_label": domains_mod.label_of(cap),
            "kinds": kinds, "kinds_label": [domains_mod.label_of(item) for item in kinds],
            "uses": uses,
            "use_label": " / ".join(domains_mod.use_label(item) for item in uses),
            "ops": ops, "ops_label": [ops_def.label_of(op) for op in ops]}


def classify(names: list[str], *, group: str = "", taken: tuple = ()) -> list[dict]:
    rows: list[dict] = []
    used = [str(item) for item in taken]
    for raw in names:
        name = str(raw or "").strip()
        if not name:
            continue
        row = classify_one(name, group=group, taken=tuple(used))
        used.append(row["id"])
        rows.append(row)
    return rows


def candidates(vendor: dict) -> list[dict]:
    """配置里声明的内置候选型号：**未验证权限**，来源由调用方如实标注。"""
    group = group_of(str((vendor or {}).get("policy_id") or ""))
    rows: list[dict] = []
    used: list[str] = []
    for item in (vendor or {}).get("models") or []:
        row = classify_one(str(item.get("name") or ""), group=group,
                           capability_hint=str(item.get("capability") or ""),
                           taken=tuple(used))
        if item.get("label"):
            row["label"] = str(item["label"])[:80]
        used.append(row["id"])
        rows.append(row)
    return rows


def public(vendor: dict, installed: bool = False) -> dict:
    """对外形状：补策略名 / 领域中文名 / 目录来源 / 已分类的候选型号。"""
    out = dict(vendor)
    out["policy_label"] = str(provider_policies.get(vendor.get("policy_id"))["label"])
    out["domains_label"] = [domains_mod.label_of(item) for item in vendor.get("domains") or []]
    rule = (provider_policies.get(str(vendor.get("policy_id") or "")).get("catalog") or {})
    out["catalog_source"] = str(rule.get("source") or "static")
    out["default_site"] = (site_of(vendor) or {}).get("id", "")
    out["installed"] = bool(installed)
    out["models"] = candidates(vendor)
    return out


def _shown_path() -> str:
    """配置的展示路径：能相对仓库根就相对（界面提示会引用它）。"""
    try:
        return spec_path().relative_to(Path(config.ROOT)).as_posix()
    except ValueError:
        return spec_path().as_posix()


def catalog() -> dict:
    """给接入页的厂商列表：已经建过连接的标 installed，界面据此提示「去列表里改」。"""
    have = {str(row.get("id") or "") for row in provider_store.providers()}
    data = doc()
    return {"spec_version": data["spec_version"], "updated": data["updated"],
            "note": data["note"], "errors": data["errors"], "path": _shown_path(),
            "vendors": [public(row, row["id"] in have) for row in data["vendors"]]}
